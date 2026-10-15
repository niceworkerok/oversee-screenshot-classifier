"""Enrolled workstations, and the credentials they hold.

A Device is the unit everything else hangs off: it is what gets enrolled, what
a policy applies to, what a supervisor is given sight of, and what gets revoked
when someone leaves. Captures belong to a device, not to a person, because the
agent cannot vouch for who is sitting at the keyboard — it records the Windows
account it saw and leaves the rest to the people who know.

Nothing here is a secret in plain form. A device credential is stored only as
a SHA-256 digest, as is the organization's enrolment key, so a copy of this
database does not let anyone enrol a machine or impersonate one.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, ClassVar

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.common.ids import uuid7
from apps.common.validators import validate_timezone
from apps.org.models import DEFAULT_CAPTURE_INTERVAL_SECONDS, CapturePolicy, Organization

# The bounds a per-device capture interval must stay within. The same thirty
# seconds to an hour the org policy used before the interval moved per-device.
MIN_CAPTURE_INTERVAL_SECONDS = 30
MAX_CAPTURE_INTERVAL_SECONDS = 3600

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


class AgentRunState(models.TextChoices):
    """Whether a supervisor wants this machine's agent running right now.

    Separate from status, which is the device's lifecycle. This is a reversible
    pause a supervisor controls from the Workstations page: STOPPED tells the
    keeper to stop the agent and not relaunch it, RUN tells it to bring the
    agent back. A revoked device stops for good through status instead; this is
    "pause this person's monitoring for a while" without decommissioning them.
    """

    RUN = "run", "Running"
    STOPPED = "stopped", "Stopped by a supervisor"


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

    # An optional label a supervisor may set on the Users page. The agent no
    # longer asks the person for anything (2026-10-13), so this is empty unless
    # a supervisor types it; a machine with none is recognised by its IP and
    # hostname instead (FR-A4). Never written by the agent.
    registered_username = models.CharField(
        max_length=100,
        blank=True,
        help_text="An optional name a supervisor can give this machine. Blank means none.",
    )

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
        # Active on arrival since the monitoring notice was removed on
        # 2026-10-11. PENDING_CONSENT remains a valid choice so rows written
        # before that still read back as what they were.
        default=DeviceStatus.ACTIVE,
    )
    # A supervisor's reversible pause, polled by the keeper a few times a
    # minute. Distinct from status: an active device can be momentarily stopped
    # and resumed without changing what it is.
    run_state = models.CharField(
        max_length=20,
        choices=AgentRunState.choices,
        default=AgentRunState.RUN,
    )
    # How often this developer's screen is captured, set per developer by the
    # supervisor. The rest of the rules (jitter, blocklist, image size, how
    # often the agent checks in) are still the organization's, from the policy;
    # only the interval is individual.
    capture_interval_seconds = models.PositiveIntegerField(
        default=DEFAULT_CAPTURE_INTERVAL_SECONDS,
        validators=[
            MinValueValidator(MIN_CAPTURE_INTERVAL_SECONDS),
            MaxValueValidator(MAX_CAPTURE_INTERVAL_SECONDS),
        ],
        help_text="Seconds between screenshots for this developer.",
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
    # The address this machine last connected from, recorded on enrol,
    # heartbeat and upload. Since the agent asks for no name, this is how a
    # supervisor recognises a developer's PC (FR-A4, FR-R1).
    last_seen_ip = models.GenericIPAddressField(null=True, blank=True)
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


class DeviceCredential(models.Model):
    """The token a device authenticates with, stored as a digest.

    One live credential per device. It does not expire; it is checked against
    this table on every request, so withdrawing a device locks it out at once
    rather than at the end of some window.

    Revoked rows are kept rather than deleted. A device presenting an old token
    is how an agent that missed its policy poll discovers it has been
    withdrawn, and answering "withdrawn" rather than "unknown token" is the
    difference between an agent that stops and purges and one that retries all
    day.

    This replaced a rotating refresh credential that also detected a stolen
    copy being replayed. What that cost, and why it was not worth it here, is
    in `apps/devices/auth.py` and `specs/plan.md` C2.
    """

    device = models.ForeignKey(
        Device,
        on_delete=models.CASCADE,
        related_name="credentials",
    )
    token_hash = models.CharField(max_length=64, unique=True, editable=False)

    issued_at = models.DateTimeField(default=timezone.now, editable=False)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering: ClassVar[list[str]] = ["-issued_at"]
        indexes: ClassVar[list] = [
            models.Index(fields=["device", "-issued_at"], name="credential_device_recent"),
        ]

    def __str__(self) -> str:
        return f"Credential for {self.device.hostname} ({self.state})"

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None

    @property
    def state(self) -> str:
        return "revoked" if self.is_revoked else "active"


class ConsentRecord(models.Model):
    """Evidence that a person was told what is collected before it was.

    **Historical as of 2026-10-11.** Nothing writes one any more: the
    monitoring notice was removed from the agent and capture no longer waits
    on an acknowledgement (`specs/plan.md` §2.7). The model and its rows stay
    because they are the answer to "was this person told" for the period when
    they were, and deleting the evidence of a promise that was kept is not
    tidying up.

    The disclosure digest is stored rather than just the version number
    because it proves which wording somebody actually read. Append-only, for
    the same reason: an answer that can be rewritten is not evidence.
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


class AgentRelease(models.Model):
    """One published build of the agent that a workstation can download.

    There is one kind of download: the agent, which is also its own installer
    and keeper. A separate stop tool was planned and then dropped — stopping is
    controlled from the server now, not by anything a developer runs — so this
    no longer carries a "kind".

    The file is stored outside MEDIA_ROOT and served by a view, for the same
    reason screenshots are: a directory that a web server hands out directly
    is a second way in that skips everything this application knows about.

    The digest is recorded because this is an executable that people are being
    asked to run on their own machine. Somebody who wants to check that what
    they downloaded is what the server meant to publish can, and somebody
    investigating a workstation later can tell which build it was.
    """

    version = models.CharField(
        max_length=40,
        help_text="As reported by the built file, so it matches what the agent sends.",
    )
    filename = models.CharField(
        max_length=200,
        help_text="What the download is called when it reaches the workstation.",
    )
    sha256 = models.CharField(max_length=64, help_text="Of the file as published.")
    size_bytes = models.PositiveBigIntegerField()
    published_at = models.DateTimeField(default=timezone.now, editable=False)
    # Set by the publish command rather than chosen in a form: the current
    # build is whichever was published last and not superseded.
    is_current = models.BooleanField(default=False)

    class Meta:
        ordering: ClassVar[list[str]] = ["-published_at"]
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["is_current"],
                condition=Q(is_current=True),
                name="one_current_release",
            ),
            # The same bytes published twice is the same release. Re-running a
            # build that changed nothing should not create a second row.
            models.UniqueConstraint(fields=["sha256"], name="one_release_per_digest"),
        ]

    def __str__(self) -> str:
        suffix = " (current)" if self.is_current else ""
        return f"Agent {self.version}{suffix}"

    @property
    def size_mb(self) -> float:
        return round(self.size_bytes / 1_048_576, 1)
