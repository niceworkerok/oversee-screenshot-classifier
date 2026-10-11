"""A person's day as a sheet of frames.

The page this feeds is modelled on a photographer's contact sheet rather than
a dashboard: a day in time order, one cell per ten minutes, each holding the
frame that stands for it. That shape comes from the question a supervisor
actually asks, which is never "what is the total" first — it is "what was
happening at eleven, and why is there nothing at two".

Two decisions here are about honesty rather than layout.

A cell with no capture is a cell, not a smaller gap between other cells. The
day is a fixed grid of ten-minute slots whether or not anything landed in
them, so an afternoon with nothing in it looks like an afternoon with nothing
in it (`specs/constitution.md` P3).

Activity is reported as minutes observed working out of minutes elapsed, and
nothing here turns that into a grade. The agent reports foreground, idle,
locked and unobservable intervals; "active" means a foreground interval, and
the page says so in words. Products in this category paint that figure green
and call it productivity, which asserts something nobody measured.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.utils import timezone

from apps.activity.models import ActivityInterval, IntervalKind
from apps.captures.models import CaptureGroup, Screenshot
from apps.devices.models import Device

# How much of the day one cell stands for. Ten minutes because that is the
# granularity a day is read at: short enough that a cell is one activity,
# long enough that a worked day is a page rather than a scroll.
SLOT_MINUTES = 10
SLOTS_PER_HOUR = 60 // SLOT_MINUTES


@dataclass
class Frame:
    """One ten-minute slot on the sheet."""

    starts_at: datetime
    # The capture that stands for the slot: the newest one in it, because the
    # most recent thing on screen is the most useful single answer to "what
    # was happening here".
    screenshot: Screenshot | None = None
    # How many capture moments fell in the slot. Shown when it is more than
    # one so nobody reads a single frame as the only thing that was recorded.
    moments: int = 0
    # Monitors attached at that moment. The frame shows one of them.
    screens: int = 1
    # Why there is no picture, when a rule is the reason rather than absence.
    suppressed: str = ""
    active_seconds: float = 0.0
    observed_seconds: float = 0.0

    @property
    def label(self) -> str:
        return self.starts_at.strftime("%H:%M")

    @property
    def active_minutes(self) -> int:
        return round(self.active_seconds / 60)

    @property
    def active_share(self) -> float:
        """Fraction of the slot spent in a foreground application."""
        return round(min(100.0, self.active_seconds * 100 / (SLOT_MINUTES * 60)), 1)

    @property
    def has_picture(self) -> bool:
        return self.screenshot is not None

    @property
    def is_empty(self) -> bool:
        """Nothing at all was recorded: no picture, no suppression, no time."""
        return self.screenshot is None and not self.suppressed and self.observed_seconds <= 0

    @property
    def is_future(self) -> bool:
        """This slot has not happened yet.

        Worth its own answer because the page reads newest-first, so the
        current hour leads with slots that are still to come. Drawing those as
        "nothing recorded" would say the agent saw nothing when the truth is
        that the time has not arrived — exactly the conflation this product
        avoids everywhere else (`specs/constitution.md` P3).
        """
        return self.starts_at > timezone.now()


@dataclass
class Hour:
    """One row of the sheet."""

    starts_at: datetime
    frames: list[Frame] = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.starts_at.strftime("%H:%M")

    @property
    def active_seconds(self) -> float:
        return sum(frame.active_seconds for frame in self.frames)

    @property
    def worked(self) -> str:
        return format_span(self.active_seconds)

    @property
    def newest_first(self) -> list[Frame]:
        """The hour's slots with the most recent one first.

        The page is read newest-first, so the latest frame is the first thing
        on it rather than something to scroll to. `frames` stays in clock
        order because the band at the top of the page is a clock and must not
        run backwards.

        Slots that have not happened yet are left out rather than drawn
        empty.
        """
        return [frame for frame in reversed(self.frames) if not frame.is_future]

    @property
    def has_anything(self) -> bool:
        return any(not frame.is_empty for frame in self.frames)


@dataclass
class Sheet:
    """A whole day, as the page renders it."""

    device: Device
    day: datetime
    hours: list[Hour]
    captures: int
    suppressed: int

    @property
    def active_seconds(self) -> float:
        return sum(hour.active_seconds for hour in self.hours)

    @property
    def worked(self) -> str:
        return format_span(self.active_seconds)

    @property
    def ribbon(self) -> list[dict[str, object]]:
        """The whole day as one band, a column per hour.

        The hero of the page: the shape of a day before any of its detail.
        An hour rather than a ten-minute slot, because a hundred and
        forty-four marks across a page is six pixels each — true, and far too
        fine for the one thing on the page that has to be readable at a
        glance. The ten-minute detail is in the frames below.

        Each column fills from the bottom: worked time first, then time at
        the machine that was not working, so the two stack to the share of
        the hour the agent saw anything at all. Whatever is left unfilled is
        time nothing was recorded.
        """
        marks: list[dict[str, object]] = []
        for hour in self.hours:
            worked = hour.active_seconds
            observed = sum(frame.observed_seconds for frame in hour.frames)
            marks.append(
                {
                    "label": hour.label,
                    "worked": _share_of_hour(worked),
                    "present": _share_of_hour(max(0.0, observed - worked)),
                    "held": any(frame.suppressed for frame in hour.frames),
                    "minutes": round(worked / 60),
                }
            )
        return marks


def _share_of_hour(seconds: float) -> float:
    return round(min(100.0, seconds * 100 / 3600), 2)


def format_span(seconds: float) -> str:
    """A duration a person reads at a glance: 6h 12m, or 48m."""
    minutes = int(seconds // 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"


def sheet_for(device: Device, *, since: datetime) -> Sheet:
    """Build one day's sheet for one machine."""
    until = since + timedelta(days=1)

    groups = list(
        CaptureGroup.objects.filter(device=device, captured_at__gte=since, captured_at__lt=until)
        .prefetch_related("screenshots__asset")
        .order_by("captured_at")
    )
    intervals = list(
        ActivityInterval.objects.filter(
            device=device, started_at__lt=until, ended_at__gt=since
        ).order_by("started_at")
    )

    hours = [
        Hour(
            starts_at=since + timedelta(hours=index),
            frames=[
                Frame(starts_at=since + timedelta(hours=index, minutes=SLOT_MINUTES * slot))
                for slot in range(SLOTS_PER_HOUR)
            ],
        )
        for index in range(24)
    ]
    frames = [frame for hour in hours for frame in hour.frames]

    captured = 0
    suppressed = 0

    for group in groups:
        frame = frames[_slot_of(group.captured_at, since)]
        frame.moments += 1

        shots = list(group.screenshots.all())
        if shots:
            captured += len(shots)
            # The newest wins, so a slot shows the end of what happened in it.
            frame.screenshot = shots[0]
            frame.screens = group.display_count or 1
            frame.suppressed = ""
        elif group.suppressed and frame.screenshot is None:
            suppressed += 1
            frame.suppressed = group.get_suppressed_display()

    for interval in intervals:
        _spread(interval, frames, since, until)

    return Sheet(
        device=device,
        day=since,
        hours=hours,
        captures=captured,
        suppressed=suppressed,
    )


def _slot_of(moment: datetime, since: datetime) -> int:
    """Which cell a moment belongs to, clamped inside the day."""
    elapsed = (timezone.localtime(moment) - timezone.localtime(since)).total_seconds()
    return max(0, min(24 * SLOTS_PER_HOUR - 1, int(elapsed // (SLOT_MINUTES * 60))))


def _spread(
    interval: ActivityInterval, frames: list[Frame], since: datetime, until: datetime
) -> None:
    """Add an interval's seconds to every cell it touches.

    Split rather than attributed to the cell it started in. An interval that
    runs from 09:58 to 10:14 is sixteen minutes of three different cells, and
    putting all of it in the first would make one cell claim more time than it
    has room for.
    """
    start = max(interval.started_at, since)
    end = min(interval.ended_at, until)
    working = interval.kind == IntervalKind.FOREGROUND

    cursor = start
    while cursor < end:
        index = _slot_of(cursor, since)
        boundary = since + timedelta(minutes=SLOT_MINUTES * (index + 1))
        slice_end = min(end, boundary)
        seconds = (slice_end - cursor).total_seconds()

        frames[index].observed_seconds += seconds
        if working:
            frames[index].active_seconds += seconds

        cursor = slice_end
