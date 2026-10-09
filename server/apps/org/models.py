"""Organizations and the capture policy that governs every agent.

A CapturePolicy is the single place that decides what an agent does: how often
it captures, when it stops for idleness, what it refuses to capture, how long
the images are kept, and what the monitored person is told before any of it
starts. Agents hold no defaults of their own worth trusting, so this is the
whole behavioural contract (specs/spec.md FR-L1).

Policies are versioned and, once an agent or a consent record refers to a
version, that version's parameters are frozen. The reason is evidential: a
screenshot is reviewed weeks later, and "what were the rules when this was
taken" has to have one answer. If parameters could be edited in place, a
policy could be tightened retroactively and the captures would silently
misrepresent the rules that produced them.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, ClassVar

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

# Defaults come from specs/design.md §3.1. They are named here so the table,
# the admin forms and the tests all agree on one set of numbers.
DEFAULT_CAPTURE_INTERVAL_SECONDS = 180
DEFAULT_INTERVAL_JITTER_PCT = 15
DEFAULT_MIN_CAPTURE_GAP_SECONDS = 30
DEFAULT_IDLE_THRESHOLD_SECONDS = 300
DEFAULT_KEYFRAME_INTERVAL_SECONDS = 1800
DEFAULT_PHASH_DEDUP_DISTANCE = 3
DEFAULT_IMAGE_LONG_EDGE_PX = 1920
DEFAULT_WEBP_QUALITY = 70
DEFAULT_MAX_IMAGE_BYTES = 1_500_000
DEFAULT_MAX_SPOOL_MB = 2048
DEFAULT_MAX_UPLOAD_KBPS = 512
DEFAULT_HEARTBEAT_INTERVAL_SECONDS = 60
DEFAULT_POLICY_POLL_INTERVAL_SECONDS = 300
DEFAULT_PAUSE_MAX_MINUTES = 15
DEFAULT_PAUSE_DAILY_BUDGET_MINUTES = 60
DEFAULT_RETENTION_DAYS = 30

# A title pattern longer than this is almost certainly a mistake, and long
# patterns are where catastrophic backtracking hides.
MAX_TITLE_PATTERN_LENGTH = 200


class PolicyImmutableError(Exception):
    """Raised when a policy version that agents already use is edited.

    Not a ValidationError: this is not bad user input to be shown next to a
    form field, it is an attempt to rewrite history that must fail loudly
    wherever it comes from, including a shell or a data migration.
    """


def validate_process_names(value: Any) -> None:
    """Blocked processes must be a flat list of executable names."""
    if not isinstance(value, list):
        raise ValidationError("Blocked processes must be a list.")
    for entry in value:
        if not isinstance(entry, str) or not entry.strip():
            raise ValidationError("Each blocked process must be a non-empty name.")
        if "/" in entry or "\\" in entry:
            raise ValidationError(
                f"{entry!r} looks like a path. Use the executable name only, "
                "for example 'keepass.exe'."
            )


def validate_title_patterns(value: Any) -> None:
    """Blocked title patterns must be a list of usable regular expressions.

    Each pattern is compiled here so a typo is rejected at configuration time
    rather than silently failing to match on every workstation.

    This checks that a pattern compiles and is not absurdly long. It does not
    prove the pattern is safe from catastrophic backtracking, which Python
    cannot decide in general. The agent compiles these with a match timeout and
    treats a timeout as a match, so a pathological pattern suppresses a capture
    rather than hanging the agent or leaking the screen.
    """
    if not isinstance(value, list):
        raise ValidationError("Blocked title patterns must be a list.")
    for entry in value:
        if not isinstance(entry, str) or not entry.strip():
            raise ValidationError("Each blocked title pattern must be a non-empty string.")
        if len(entry) > MAX_TITLE_PATTERN_LENGTH:
            raise ValidationError(
                f"Pattern is longer than {MAX_TITLE_PATTERN_LENGTH} characters: {entry[:40]!r}…"
            )
        try:
            re.compile(entry)
        except re.error as exc:
            raise ValidationError(f"{entry!r} is not a valid regular expression: {exc}") from exc


class Organization(models.Model):
    """The tenant that owns devices, policies and supervisors.

    One row in the proof of concept. It exists now so multi-tenancy later is a
    filter added to queries rather than a migration of every table.
    """

    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=80, unique=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering: ClassVar[list[str]] = ["name"]

    def __str__(self) -> str:
        return self.name


class CapturePolicy(models.Model):
    """One immutable version of an organization's monitoring rules."""

    # Reverse relations that must NOT freeze a policy version. Anything that
    # merely records history (an audit entry naming the policy, say) belongs
    # here; anything an agent relies on does not.
    NON_LOCKING_RELATIONS: ClassVar[frozenset[str]] = frozenset()

    # Fields an agent's behaviour depends on. Frozen once the version is in
    # use; everything outside this set stays editable.
    BEHAVIOURAL_FIELDS: ClassVar[tuple[str, ...]] = (
        "capture_interval_seconds",
        "interval_jitter_pct",
        "min_capture_gap_seconds",
        "idle_threshold_seconds",
        "keyframe_interval_seconds",
        "phash_dedup_distance",
        "image_long_edge_px",
        "webp_quality",
        "max_image_bytes",
        "max_spool_mb",
        "max_upload_kbps",
        "defer_on_metered",
        "heartbeat_interval_seconds",
        "policy_poll_interval_seconds",
        "pause_max_minutes",
        "pause_daily_budget_minutes",
        "blocked_processes",
        "blocked_title_patterns",
        "retention_days",
        "disclosure_text",
    )

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="policies",
    )
    version = models.PositiveIntegerField(
        help_text="Increments per organization. Agents report which version they applied."
    )
    is_active = models.BooleanField(
        default=False,
        help_text="The version served to agents. At most one per organization.",
    )

    # --- Capture cadence (FR-P1, FR-P2, FR-P3, FR-P6) ---------------------
    capture_interval_seconds = models.PositiveIntegerField(
        default=DEFAULT_CAPTURE_INTERVAL_SECONDS,
        validators=[MinValueValidator(30), MaxValueValidator(3600)],
    )
    interval_jitter_pct = models.PositiveIntegerField(
        default=DEFAULT_INTERVAL_JITTER_PCT,
        validators=[MaxValueValidator(50)],
        help_text="Spreads captures so a fleet does not upload in lockstep.",
    )
    min_capture_gap_seconds = models.PositiveIntegerField(
        default=DEFAULT_MIN_CAPTURE_GAP_SECONDS,
        validators=[MinValueValidator(5)],
        help_text="Floor between activity-triggered captures.",
    )
    idle_threshold_seconds = models.PositiveIntegerField(
        default=DEFAULT_IDLE_THRESHOLD_SECONDS,
        validators=[MinValueValidator(60), MaxValueValidator(7200)],
        help_text="No input for this long and capture stops until input resumes.",
    )
    keyframe_interval_seconds = models.PositiveIntegerField(
        default=DEFAULT_KEYFRAME_INTERVAL_SECONDS,
        validators=[MinValueValidator(60)],
        help_text="A full image is uploaded at least this often, however similar it looks.",
    )
    phash_dedup_distance = models.PositiveIntegerField(
        default=DEFAULT_PHASH_DEDUP_DISTANCE,
        validators=[MaxValueValidator(16)],
        help_text="0 disables near-duplicate suppression.",
    )

    # --- Encoding (FR-P7, FR-S3) ------------------------------------------
    image_long_edge_px = models.PositiveIntegerField(
        default=DEFAULT_IMAGE_LONG_EDGE_PX,
        validators=[MinValueValidator(640), MaxValueValidator(3840)],
    )
    webp_quality = models.PositiveIntegerField(
        default=DEFAULT_WEBP_QUALITY,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
    )
    max_image_bytes = models.PositiveIntegerField(
        default=DEFAULT_MAX_IMAGE_BYTES,
        validators=[MinValueValidator(1024)],
        help_text="Ingest rejects anything larger.",
    )

    # --- Spool and upload (FR-U4, FR-U5, FR-U8, FR-L1) --------------------
    max_spool_mb = models.PositiveIntegerField(
        default=DEFAULT_MAX_SPOOL_MB,
        validators=[MinValueValidator(64)],
        help_text="At the cap the oldest unsent captures are dropped, and the drop is recorded.",
    )
    max_upload_kbps = models.PositiveIntegerField(
        default=DEFAULT_MAX_UPLOAD_KBPS,
        help_text="0 means unlimited.",
    )
    defer_on_metered = models.BooleanField(
        default=True,
        help_text="Hold uploads on a metered connection. Capture continues and spools.",
    )
    heartbeat_interval_seconds = models.PositiveIntegerField(
        default=DEFAULT_HEARTBEAT_INTERVAL_SECONDS,
        validators=[MinValueValidator(10), MaxValueValidator(3600)],
    )
    policy_poll_interval_seconds = models.PositiveIntegerField(
        default=DEFAULT_POLICY_POLL_INTERVAL_SECONDS,
        validators=[MinValueValidator(30), MaxValueValidator(3600)],
        help_text="Also bounds how long a revoked device can keep capturing.",
    )

    # --- What the monitored person controls (FR-C1, FR-C5, FR-C6) ---------
    pause_max_minutes = models.PositiveIntegerField(
        default=DEFAULT_PAUSE_MAX_MINUTES,
        validators=[MinValueValidator(1)],
        help_text="Longest single pause a person may take.",
    )
    pause_daily_budget_minutes = models.PositiveIntegerField(
        default=DEFAULT_PAUSE_DAILY_BUDGET_MINUTES,
        help_text="Total pause minutes per day. 0 disables pausing entirely.",
    )
    blocked_processes = models.JSONField(
        default=list,
        blank=True,
        validators=[validate_process_names],
        help_text="Executable names never captured, e.g. a password manager.",
    )
    blocked_title_patterns = models.JSONField(
        default=list,
        blank=True,
        validators=[validate_title_patterns],
        help_text="Window-title regular expressions never captured.",
    )
    disclosure_text = models.TextField(
        help_text=(
            "Shown to the monitored person before the first capture, and "
            "acknowledged before any image is accepted. Markdown."
        )
    )

    # --- Lifecycle --------------------------------------------------------
    retention_days = models.PositiveIntegerField(
        default=DEFAULT_RETENTION_DAYS,
        help_text="Captures older than this are deleted. 0 deletes on the next run.",
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    # Points at the Oversee profile, not the Django user, so "who created
    # this" means the same thing here as on an audit row and an enrolment
    # token. A string reference avoids importing accounts, which imports this
    # module for Organization.
    created_by = models.ForeignKey(
        "accounts.UserProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_policies",
    )

    class Meta:
        ordering: ClassVar[list[str]] = ["organization", "-version"]
        verbose_name_plural = "capture policies"
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["organization", "version"],
                name="unique_policy_version_per_org",
            ),
            models.UniqueConstraint(
                fields=["organization"],
                condition=Q(is_active=True),
                name="one_active_policy_per_org",
            ),
            # Capture may not begin without a disclosure to acknowledge, so a
            # policy with no disclosure text is not a valid policy at all
            # (specs/constitution.md P1).
            models.CheckConstraint(
                condition=~Q(disclosure_text=""),
                name="disclosure_text_not_empty",
            ),
        ]

    def __str__(self) -> str:
        suffix = " (active)" if self.is_active else ""
        return f"{self.organization} policy v{self.version}{suffix}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        changed = self.changed_behavioural_fields()
        if changed and self.is_referenced:
            raise PolicyImmutableError(
                f"Policy v{self.version} is already in use by agents or consent "
                f"records, so {', '.join(sorted(changed))} cannot be changed. "
                "Clone it to a new version instead."
            )
        super().save(*args, **kwargs)

    @property
    def disclosure_sha256(self) -> str:
        """Digest of the exact text a person acknowledged.

        Computed rather than stored, so it cannot drift from the text. A
        consent record keeps this digest, which is what lets us show later
        precisely which wording someone agreed to.
        """
        return hashlib.sha256(self.disclosure_text.encode("utf-8")).hexdigest()

    @property
    def is_referenced(self) -> bool:
        """True once anything an agent depends on points at this version.

        Discovered from the model's reverse relations rather than a hard-coded
        list, so a model added later (devices, consent records) freezes its
        policy without anyone having to remember to update this file.
        """
        if self._state.adding:
            return False
        for relation in self._meta.related_objects:
            accessor = relation.get_accessor_name()
            if accessor in self.NON_LOCKING_RELATIONS:
                continue
            if relation.related_model._default_manager.filter(
                **{relation.field.name: self}
            ).exists():
                return True
        return False

    def clean(self) -> None:
        """Cross-field rules that single-field validators cannot express."""
        super().clean()
        errors: dict[str, str] = {}

        if self.min_capture_gap_seconds > self.capture_interval_seconds:
            errors["min_capture_gap_seconds"] = (
                "Must not exceed the capture interval, or activity-triggered "
                "captures could never happen."
            )

        if self.keyframe_interval_seconds < self.capture_interval_seconds:
            errors["keyframe_interval_seconds"] = (
                "Must be at least the capture interval; a keyframe cannot be "
                "due more often than a capture."
            )

        if (
            self.pause_daily_budget_minutes
            and self.pause_max_minutes > self.pause_daily_budget_minutes
        ):
            errors["pause_max_minutes"] = (
                "A single pause cannot be longer than the whole daily budget."
            )

        if not self.disclosure_text.strip():
            errors["disclosure_text"] = (
                "Required. Capture cannot begin until the monitored person has "
                "acknowledged a disclosure."
            )

        if errors:
            raise ValidationError(errors)

    def changed_behavioural_fields(self) -> list[str]:
        """Behavioural fields that differ from the stored row."""
        if self._state.adding:
            return []
        stored = type(self)._default_manager.filter(pk=self.pk).first()
        if stored is None:
            return []
        return [
            field
            for field in self.BEHAVIOURAL_FIELDS
            if getattr(self, field) != getattr(stored, field)
        ]
