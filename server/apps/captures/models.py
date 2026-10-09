"""Screenshots, and the moments they were taken.

Four models, and the distinctions between them matter.

An `ImageAsset` is bytes. It is keyed by digest, so two devices showing the same
thing — or one device showing it for an hour — share a single row and a single
file.

A `CaptureGroup` is a moment: one instant on one workstation, with the context
that explains it. What application was in front, why the capture happened, and
whether it was suppressed instead of taken.

A `Screenshot` is one display within that moment. A developer with two monitors
produces one group and two screenshots, which is what lets a reviewer see both
halves of what the person was actually looking at.

A `LiveFrame` is deliberately none of the above. It is the newest small frame
from a device, overwritten each time and never retained. It exists so the live
wall can feel live without keeping a month of 15-second captures, and it is
kept apart from history so it can never be mistaken for evidence.
"""

from __future__ import annotations

from datetime import timedelta
from typing import ClassVar

from django.db import models
from django.utils import timezone

from apps.common.ids import uuid7

# A capture whose declared time is further ahead than this is refused: a clock
# that wrong makes the timestamp meaningless, and accepting it would put a
# capture in a part of the timeline that has not happened.
MAX_CLOCK_SKEW_AHEAD = timedelta(hours=24)

# Beyond this the capture's own timestamp is shown with a warning, because a
# reviewer reading a time needs to know when not to trust it.
SUSPICIOUS_CLOCK_SKEW = timedelta(minutes=5)


class CaptureReason(models.TextChoices):
    """Why a capture happened. Shown to reviewers, so it has to be honest."""

    INTERVAL = "interval", "Scheduled interval"
    ACTIVITY = "activity", "Application changed"
    RESUME_FROM_IDLE = "resume_from_idle", "Returned from idle"
    TOPOLOGY_CHANGE = "topology_change", "Displays changed"
    MANUAL_KEYFRAME = "manual_keyframe", "Periodic keyframe"


class SuppressionReason(models.TextChoices):
    """Why a capture was recorded without an image.

    A suppressed capture is still a row. The alternative is a silent hole in
    the timeline, and a reviewer cannot tell a hole caused by a privacy rule
    from one caused by a broken agent (specs/constitution.md P3).
    """

    BLOCKLIST = "blocklist", "Sensitive application in foreground"
    LOCKED = "locked", "Session locked"
    SECURE_DESKTOP = "secure_desktop", "Windows secure desktop"
    PAUSED = "paused", "Monitoring paused by the user"


class ImageAsset(models.Model):
    """The bytes of one image, shared by every screenshot that matches it."""

    sha256 = models.CharField(max_length=64, primary_key=True)
    byte_size = models.PositiveIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    image_format = models.CharField(max_length=10, default="webp")

    # How many screenshots point here. Retention unlinks the file when this
    # reaches zero, so an image shared by two captures is not removed when only
    # one of them expires.
    reference_count = models.PositiveIntegerField(default=0)
    has_thumbnail = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering: ClassVar[list[str]] = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.sha256[:12]}… {self.width}x{self.height} ({self.byte_size} bytes)"

    # No stored path. It is derived from the digest by the blob store, so there
    # is no second copy of the location to fall out of step with the file.


class CaptureGroup(models.Model):
    """One capture instant on one device."""

    # Supplied by the agent, so a capture is named before the server has seen
    # it. That is what makes a retried upload converge on one row instead of
    # creating a second (specs/spec.md FR-U6).
    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)

    device = models.ForeignKey(
        "devices.Device",
        on_delete=models.CASCADE,
        related_name="capture_groups",
    )

    captured_at = models.DateTimeField(help_text="When the agent says it took this, in UTC.")
    received_at = models.DateTimeField(
        default=timezone.now,
        editable=False,
        help_text="When the server accepted it. Kept separately so a wrong agent clock is visible.",
    )
    # Stored rather than looked up from the device, because a laptop that
    # travels changes zone and a capture must still render in the local time it
    # was actually taken in.
    device_timezone = models.CharField(max_length=64, default="UTC")

    reason = models.CharField(max_length=20, choices=CaptureReason.choices)
    suppressed = models.CharField(
        max_length=20,
        choices=SuppressionReason.choices,
        blank=True,
        help_text="Set when the moment was recorded without an image.",
    )

    foreground_process = models.CharField(max_length=200, blank=True)
    foreground_title = models.CharField(max_length=500, blank=True)
    display_count = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering: ClassVar[list[str]] = ["-captured_at"]
        indexes: ClassVar[list] = [
            # The timeline query: one device, one day, in order.
            models.Index(fields=["device", "-captured_at"], name="capture_device_recent"),
            # Time categorisation and the activity report group by process.
            models.Index(fields=["foreground_process", "captured_at"], name="capture_process_time"),
        ]

    def __str__(self) -> str:
        label = self.suppressed or self.reason
        return f"{self.device_id} at {self.captured_at:%Y-%m-%d %H:%M:%S} ({label})"

    @property
    def was_suppressed(self) -> bool:
        return bool(self.suppressed)

    @property
    def clock_skew(self) -> timedelta:
        """How far the agent's clock was from the server's.

        Positive means the agent claimed a time ahead of the server.
        """
        return self.captured_at - self.received_at

    @property
    def has_suspicious_clock(self) -> bool:
        """Whether a reviewer should distrust this capture's own timestamp."""
        return abs(self.clock_skew) > SUSPICIOUS_CLOCK_SKEW

    def local_captured_at(self) -> str:
        """The capture time as the wall clock in front of the person read it."""
        from zoneinfo import ZoneInfo

        try:
            zone = ZoneInfo(self.device_timezone)
        except Exception:  # a bad zone must not break a reviewer timeline
            zone = ZoneInfo("UTC")
        return self.captured_at.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S")


class Screenshot(models.Model):
    """One display's image within a capture group."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)

    group = models.ForeignKey(
        CaptureGroup,
        on_delete=models.CASCADE,
        related_name="screenshots",
    )
    # Denormalised from the group. Every listing filters by device and orders by
    # time, and carrying both here turns that into one index scan instead of a
    # join on every page of a reviewer's day.
    device = models.ForeignKey(
        "devices.Device",
        on_delete=models.CASCADE,
        related_name="screenshots",
    )
    captured_at = models.DateTimeField()

    display_index = models.PositiveSmallIntegerField(default=0)
    is_foreground_display = models.BooleanField(
        default=True,
        help_text="Whether the foreground window was on this display.",
    )

    # PROTECT: an asset must not disappear from under a screenshot. Retention
    # deletes screenshots first and only then unlinks assets nothing points at.
    asset = models.ForeignKey(
        ImageAsset,
        on_delete=models.PROTECT,
        related_name="screenshots",
    )

    class Meta:
        ordering: ClassVar[list[str]] = ["-captured_at", "display_index"]
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["group", "display_index"],
                name="one_screenshot_per_display_per_group",
            ),
        ]
        indexes: ClassVar[list] = [
            models.Index(fields=["device", "-captured_at"], name="screenshot_device_recent"),
        ]

    def __str__(self) -> str:
        return f"{self.device_id} display {self.display_index} at {self.captured_at:%H:%M:%S}"


class LiveFrame(models.Model):
    """The newest preview frame from a device, overwritten each time.

    Kept apart from `Screenshot` on purpose, in three ways. There is exactly one
    row per device, enforced by making the device the primary key. The file is
    stored under the device id rather than a content digest, so replacing it
    cannot interfere with a retained capture that happens to be identical. And
    it is never part of history, so nothing that reads the timeline can pick it
    up and present it as a record of what happened.

    It is still a picture of somebody's screen, so viewing one is still logged.
    """

    device = models.OneToOneField(
        "devices.Device",
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="live_frame",
    )

    captured_at = models.DateTimeField(help_text="When the agent took this frame, in UTC.")
    received_at = models.DateTimeField(default=timezone.now)
    byte_size = models.PositiveIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()

    def __str__(self) -> str:
        return f"Live frame for {self.device_id} at {self.captured_at:%H:%M:%S}"

    def is_stale(self, *, after: timedelta = timedelta(seconds=60)) -> bool:
        """Whether this frame is too old to present as current.

        The live wall must show a stale frame as stale. A frozen picture
        presented as live would have a reviewer drawing conclusions about a
        machine that stopped reporting an hour ago.
        """
        return timezone.now() - self.received_at > after


class CaptureGap(models.Model):
    """A stretch of time whose data was destroyed before it could be sent.

    The agent's spool is allowed to drop captures — a workstation offline for a
    week cannot keep everything — but it is not allowed to do so silently. This
    is the row that makes the difference. Without it a reviewer looking at a
    quiet hour cannot tell a person who did no work from an agent that crashed
    from a disk that filled, and `specs/constitution.md` P3 requires those to be
    distinguishable.

    So this is not telemetry, it is part of the record. The timeline draws it as
    an explained gap, labelled with why and how much went.

    Deduplicated on the device and the window rather than on a client-chosen
    identifier. A heartbeat is retried, so the same drop arrives more than once,
    and the agent's spool had no identifier to offer. Two genuinely distinct
    drops covering exactly the same window with the same count would merge,
    which loses nothing a reviewer can see: the stretch that is missing is the
    same either way.
    """

    class Reason(models.TextChoices):
        QUOTA_EXCEEDED = "quota_exceeded", "Spool size cap reached"

    device = models.ForeignKey(
        "devices.Device",
        on_delete=models.CASCADE,
        related_name="capture_gaps",
    )

    reason = models.CharField(max_length=32, choices=Reason.choices)

    # The stretch now missing. This is what the timeline needs: a count alone
    # would tell a reviewer that something went without telling them when, and
    # "some captures were lost today" explains nothing about a quiet hour.
    earliest_captured_at = models.DateTimeField()
    latest_captured_at = models.DateTimeField()

    capture_count = models.PositiveIntegerField()
    bytes_freed = models.PositiveBigIntegerField()

    # The agent's clock when it dropped them, kept apart from when the server
    # heard about it, which can be much later on a machine that was offline.
    dropped_at = models.DateTimeField()
    reported_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering: ClassVar[list[str]] = ["-earliest_captured_at"]
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["device", "earliest_captured_at", "latest_captured_at"],
                name="one_gap_per_device_and_window",
            ),
            models.CheckConstraint(
                condition=models.Q(latest_captured_at__gte=models.F("earliest_captured_at")),
                name="gap_ends_after_it_starts",
            ),
        ]
        indexes: ClassVar[list] = [
            # The timeline query: one device, one day, overlapping gaps.
            models.Index(fields=["device", "-earliest_captured_at"], name="gap_device_recent"),
        ]

    def __str__(self) -> str:
        return (
            f"{self.device_id} lost {self.capture_count} captures "
            f"{self.earliest_captured_at:%Y-%m-%d %H:%M} to {self.latest_captured_at:%H:%M}"
        )

    @property
    def window(self) -> timedelta:
        return self.latest_captured_at - self.earliest_captured_at
