"""Enrolled workstations, and the credentials they hold.

A Device is the unit everything else hangs off: it is what gets enrolled, what
a policy applies to, what a supervisor is given sight of, and what gets revoked
when someone leaves. Captures belong to a device, not to a person, because the
agent cannot vouch for who is sitting at the keyboard — it records the Windows
account it saw and leaves the rest to the people who know.

Nothing here is a secret in plain form. An enrolment token and a refresh
credential are both stored only as SHA-256 digests, so a copy of this database
does not let anyone enrol a machine or impersonate one (specs/spec.md FR-A1).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, ClassVar

from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.common.ids import uuid7
from apps.common.validators import validate_timezone
from apps.org.models import CapturePolicy, Organization

# A token an administrator hands to someone should be usable today or tomorrow,
# not months from now if the note gets forwarded on.
ENROLLMENT_TOKEN_LIFETIME = timedelta(hours=48)

# A device is shown as offline after this many missed heartbeats. Three rather
# than one, so a single dropped request does not make a working machine look
# like an absent person.
MISSED_HEARTBEATS_BEFORE_OFFLINE = 3

# Past this the agent is told its clock is wrong, because beyond a few minutes
# a capture's own timestamp stops being a reliable account of when it happened.
# The same five minutes the capture models treat as suspicious.
SUSPICIOUS_CLOCK_OFFSET_MS = 5 * 60 * 1000

# Heartbeats are cleared after this. They are operational telemetry rather than
# a record of anyone's work, and keeping a month of them would say nothing a
# week does not. Enforced by retention (specs/plan.md V24).
HEARTBEAT_RETENTION = timedelta(days=7)


class ConsentImmutableError(Exception):
    """Raised on any attempt to change or remove a consent record."""


class DeviceStatus(models.TextChoices):
    # Enrolled, but the monitored person has not yet acknowledged the
    # disclosure. Captures are refused until they have (constitution P1).
    PENDING_CONSENT = "pending_consent", "Pending consent"
    ACTIVE = "active", "Active"
    # An administrator has withdrawn this device. The agent stops capturing and
    # purges its spool at the next policy poll.
    REVOKED = "revoked", "Revoked"
    # The agent has been uninstalled and said so. Existing captures remain
    # until retention expires them.
    DECOMMISSIONED = "decommissioned", "Decommissioned"


class Device(models.Model):
    """One enrolled Windows workstation."""

    # Client-generated time-ordered id, so an agent can name itself and its
    # captures before the server has seen either.
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="devices",
    )
    # PROTECT: a policy version an agent is running must not be deletable, or
    # the rules that produced a capture could vanish from the record.
    policy = models.ForeignKey(
        CapturePolicy,
        on_delete=models.PROTECT,
        related_name="devices",
    )

    hostname = models.CharField(max_length=200)
    os_version = models.CharField(max_length=100, blank=True)
    # Derived on the agent from stable machine characteristics. Unique within
    # an organization, so reinstalling the agent re-enrols the same device
    # rather than silently creating a second one and splitting its history.
    machine_fingerprint = models.CharField(max_length=128)
    agent_version = models.CharField(max_length=40, blank=True)

    # The Windows account seen at enrolment. Not an Oversee user: the agent
    # cannot know who is actually at the keyboard.
    os_username = models.CharField(max_length=200, blank=True)
    os_user_sid = models.CharField(max_length=100, blank=True)

    display_topology = models.JSONField(
        default=list,
        blank=True,
        help_text="Displays reported at enrolment: bounds, scale, primary flag.",
    )
    device_timezone = models.CharField(
        max_length=64,
        default="UTC",
        validators=[validate_timezone],
        help_text="The workstation's own zone, recorded so a capture can be read in local time.",
    )

    status = models.CharField(
        max_length=20,
        choices=DeviceStatus.choices,
        default=DeviceStatus.PENDING_CONSENT,
    )
    enrolled_at = models.DateTimeField(default=timezone.now, editable=False)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        "accounts.UserProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="revoked_devices",
    )
    decommissioned_at = models.DateTimeField(null=True, blank=True)

    # Reported by the agent's heartbeat. Operational state, not evidence.
    last_heartbeat_at = models.DateTimeField(null=True, blank=True)
    last_capture_at = models.DateTimeField(null=True, blank=True)
    spool_depth = models.PositiveIntegerField(
        default=0,
        help_text="Captures waiting on the workstation. A rising number means uploads are failing.",
    )
    clock_offset_ms = models.IntegerField(
        default=0,
        help_text="Agent clock minus server clock. Large values make a capture's own timestamp "
        "unreliable.",
    )
    policy_version_applied = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Policy version the agent last fetched. Behind the active version means stale.",
    )

    class Meta:
        ordering: ClassVar[list[str]] = ["hostname"]
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["organization", "machine_fingerprint"],
                name="unique_device_fingerprint_per_org",
            ),
            # A revoked device without a revocation time would leave no answer
            # to "when did monitoring stop", which is exactly the question
            # asked afterwards.
            models.CheckConstraint(
                condition=~Q(status=DeviceStatus.REVOKED) | Q(revoked_at__isnull=False),
                name="revoked_device_records_when",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.hostname} ({self.get_status_display()})"

    @property
    def may_capture(self) -> bool:
        """Whether the server will accept captures from this device."""
        return self.status == DeviceStatus.ACTIVE

    @property
    def is_online(self) -> bool:
        """Whether the agent has reported recently enough.

        A device that has never reported is not online. Offline is an
        operational state and must never be read as "this person did no work":
        the review timeline shows it as an explained gap.
        """
        if self.last_heartbeat_at is None:
            return False
        window = timedelta(
            seconds=self.policy.heartbeat_interval_seconds * MISSED_HEARTBEATS_BEFORE_OFFLINE
        )
        return timezone.now() - self.last_heartbeat_at <= window

    @property
    def is_policy_stale(self) -> bool:
        """Whether the agent is running older rules than the ones in force.

        Compared against the organization's active policy, not against this
        device's own. Those are not the same question. A poll moves the device
        onto the active policy and records the version in one step, so
        comparing the two would only ever disagree in the instant between, and
        a whole fleet that had not polled since an administrator activated new
        rules would read as up to date.

        Imported locally because this is the one place a model needs a service,
        and a module-level import would tie model loading to it.
        """
        if self.policy_version_applied is None:
            return True

        from apps.org.services import NoActivePolicyError, active_policy_for

        try:
            in_force = active_policy_for(self.organization).version
        except NoActivePolicyError:
            # No active policy means nothing newer to move to, so the rules the
            # agent is running are the best available.
            in_force = self.policy.version

        return self.policy_version_applied < in_force


class EnrollmentToken(models.Model):
    """A single-use code that lets one workstation enrol.

    The code itself is never stored. An administrator sees it once, at
    creation, and only its digest is kept — so this table cannot be read to
    enrol a machine (FR-A1).
    """

    token_hash = models.CharField(max_length=64, unique=True, editable=False)

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="enrollment_tokens",
    )
    # PROTECT for the same reason as Device.policy: the version an enrolment
    # promised must stay on record.
    policy = models.ForeignKey(
        CapturePolicy,
        on_delete=models.PROTECT,
        related_name="enrollment_tokens",
    )
    created_by = models.ForeignKey(
        "accounts.UserProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="issued_enrollment_tokens",
    )
    note = models.CharField(
        max_length=200,
        blank=True,
        help_text="Who or which machine this was issued for. Shown in the audit trail.",
    )

    created_at = models.DateTimeField(default=timezone.now, editable=False)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    consumed_by_device = models.OneToOneField(
        Device,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="enrollment_token",
    )

    class Meta:
        ordering: ClassVar[list[str]] = ["-created_at"]
        constraints: ClassVar[list] = [
            models.CheckConstraint(
                condition=Q(consumed_at__isnull=True) | Q(consumed_by_device__isnull=False),
                name="consumed_token_names_its_device",
            ),
        ]

    def __str__(self) -> str:
        return f"Enrolment token for {self.organization} ({self.state})"

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    @property
    def is_consumed(self) -> bool:
        return self.consumed_at is not None

    @property
    def is_usable(self) -> bool:
        return not self.is_consumed and not self.is_expired

    @property
    def state(self) -> str:
        """A single word for display, since three booleans read poorly."""
        if self.is_consumed:
            return "consumed"
        if self.is_expired:
            return "expired"
        return "usable"


class DeviceCredential(models.Model):
    """One refresh credential issued to a device.

    Stored as a digest only. Rows are kept after rotation rather than deleted,
    because replaying a credential that has already been exchanged is the
    signal that one was stolen, and that can only be detected if the old row
    still exists (FR-A2).
    """

    device = models.ForeignKey(
        Device,
        on_delete=models.CASCADE,
        related_name="credentials",
    )
    refresh_token_hash = models.CharField(max_length=64, unique=True, editable=False)

    issued_at = models.DateTimeField(default=timezone.now, editable=False)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When this credential was exchanged. A second exchange is a reuse.",
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    rotated_to = models.OneToOneField(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="rotated_from",
        help_text="The credential issued in exchange for this one.",
    )

    class Meta:
        ordering: ClassVar[list[str]] = ["-issued_at"]
        indexes: ClassVar[list] = [
            models.Index(fields=["device", "-issued_at"], name="credential_device_recent"),
        ]

    def __str__(self) -> str:
        return f"Credential for {self.device.hostname} ({self.state})"

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    @property
    def was_used(self) -> bool:
        return self.used_at is not None

    @property
    def is_usable(self) -> bool:
        return not self.was_used and not self.is_revoked and not self.is_expired

    @property
    def state(self) -> str:
        if self.is_revoked:
            return "revoked"
        if self.was_used:
            return "used"
        if self.is_expired:
            return "expired"
        return "usable"


class ConsentRecord(models.Model):
    """Evidence that a person was told what is collected before it was.

    Capture is refused until one of these exists for the policy version the
    device is running, and a new version needs a new acknowledgement. That is
    why the disclosure digest is stored rather than just the version number: it
    proves which wording somebody actually read, and an administrator editing
    the text produces a new version requiring fresh consent rather than
    silently changing what was agreed to (specs/spec.md FR-C1).

    Append-only. A consent record is the answer to "was this person told", and
    an answer that can be rewritten is not evidence.
    """

    device = models.ForeignKey(
        Device,
        on_delete=models.CASCADE,
        related_name="consent_records",
    )
    # PROTECT: the version that was acknowledged must stay on record, or the
    # consent would point at nothing.
    policy = models.ForeignKey(
        CapturePolicy,
        on_delete=models.PROTECT,
        related_name="consent_records",
    )
    disclosure_sha256 = models.CharField(
        max_length=64,
        help_text="Digest of the exact text shown. Proves which wording was read.",
    )

    # The Windows account that clicked, not an Oversee user. The agent cannot
    # know who is actually at the keyboard, and claiming otherwise would be
    # worse than recording what it saw.
    os_username = models.CharField(max_length=200, blank=True)
    agent_version = models.CharField(max_length=40, blank=True)

    acknowledged_at = models.DateTimeField(
        help_text="When the person accepted, as the workstation reported it."
    )
    received_at = models.DateTimeField(default=timezone.now, editable=False)
    source_ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering: ClassVar[list[str]] = ["-acknowledged_at"]
        constraints: ClassVar[list] = [
            # One acknowledgement per device per wording. A retried request
            # converges on the existing row rather than adding another.
            models.UniqueConstraint(
                fields=["device", "policy", "disclosure_sha256"],
                name="one_consent_per_device_and_wording",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.device.hostname} accepted v{self.policy.version} at {self.acknowledged_at}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise ConsentImmutableError(
                "A consent record cannot be changed. It is the answer to whether "
                "this person was told, and an answer that can be rewritten is not evidence."
            )
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:  # noqa: ARG002
        raise ConsentImmutableError("A consent record cannot be deleted.")


class Heartbeat(models.Model):
    """One liveness report from an agent.

    Operational telemetry, not evidence. A row per beat exists so a supervisor
    can see *why* a device went quiet — uploads backing up, the agent crashing
    and restarting, a clock drifting — rather than only that it did. Retention
    clears these after a week (specs/design.md §3), which is why they are
    deletable where consent records and audit events are not.

    What the agent reports is deliberately limited to what the server cannot
    otherwise know: how much is waiting on the workstation, which build is
    running, which policy version it applied, and what time it thinks it is.
    The server already knows authoritatively when it last received a capture,
    so asking the agent for that too would create a second answer to a question
    that already has one.
    """

    device = models.ForeignKey(
        Device,
        on_delete=models.CASCADE,
        related_name="heartbeats",
    )

    received_at = models.DateTimeField(default=timezone.now, editable=False)
    reported_at = models.DateTimeField(
        help_text="The time the workstation believed it was when it sent this."
    )
    # Measured here by subtracting the two above, rather than accepted from the
    # agent. A clock that is wrong cannot be trusted to say how wrong it is.
    clock_offset_ms = models.IntegerField(
        default=0, help_text="Agent clock minus server clock, in milliseconds."
    )

    agent_version = models.CharField(max_length=40, blank=True)
    policy_version_applied = models.PositiveIntegerField(null=True, blank=True)

    spool_depth = models.PositiveIntegerField(
        default=0,
        help_text="Captures waiting on the workstation. A rising number means uploads are failing.",
    )
    spool_bytes = models.PositiveBigIntegerField(default=0)

    # What the agent *says* about its pause state, which is not the same as a
    # pause the server granted. Recorded so a supervisor can see the claim; it
    # is deliberately not copied onto the device, so nothing authoritative
    # treats a self-declared pause as an authorisation.
    paused_until_reported = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Pause the agent claims to be observing. A claim, not a grant.",
    )

    class Meta:
        ordering: ClassVar[list[str]] = ["-received_at"]
        indexes: ClassVar[list] = [
            # The question asked of this table: what was this device doing
            # around the time it went quiet.
            models.Index(fields=["device", "-received_at"], name="heartbeat_device_recent"),
        ]

    def __str__(self) -> str:
        return f"{self.device_id} at {self.received_at:%Y-%m-%d %H:%M:%S}"

    @property
    def has_suspicious_clock(self) -> bool:
        """Whether this agent's clock is far enough out to distrust its times."""
        return abs(self.clock_offset_ms) > SUSPICIOUS_CLOCK_OFFSET_MS
