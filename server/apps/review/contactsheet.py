"""A person's day as a sheet of frames.

One frame per capture, in time order, grouped by the hour it happened in.
That is the shape of the question a supervisor actually asks, which is never
"what is the total" first — it is "what was happening at eleven, and why is
there nothing at two".

It used to bucket the day into ten-minute slots and show the newest capture
in each, which quietly hid five of every six screenshots once the agent
started capturing every minute. A review surface that silently drops
evidence is worse than one that is hard to scroll.

Three decisions here are about honesty rather than layout.

A moment with no picture is still a frame, labelled with why — a privacy
rule, or a locked screen the agent cannot photograph. A hole in the sheet
would read as a broken agent when nothing of the kind happened
(`specs/constitution.md` P3).

Every frame carries the category its window fell into, decided by the same
rules that categorise time, so the picture and the daily total can never
disagree about what something was.

Activity is reported per hour as minutes observed working, and nothing turns
that into a grade. "Working" means a foreground interval and the page says
so in words.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.utils import timezone

from apps.activity.categories import categorise_window, rules_for
from apps.activity.models import ActivityInterval, Category, CategoryRule, IntervalKind
from apps.captures.models import CaptureGroup, Screenshot
from apps.devices.models import Device


@dataclass
class Frame:
    """One display's picture at one capture moment.

    One frame per display, not per moment: a two-monitor machine produces two
    frames at the same time, so a supervisor sees both screens rather than only
    the first. They share a timestamp and a category, and differ by which
    display they are.
    """

    at: datetime
    screenshot: Screenshot | None = None
    # How many monitors were attached at that moment, and which one this is.
    screens: int = 1
    display_index: int = 0
    # Why there is no picture, when something is the reason rather than
    # absence: a privacy rule, or a screen the agent could not photograph.
    suppressed: str = ""
    process: str = ""
    category: Category | None = None
    rule: CategoryRule | None = None

    @property
    def label(self) -> str:
        return timezone.localtime(self.at).strftime("%H:%M")

    @property
    def screen_label(self) -> str:
        """Which monitor this is, shown only when there is more than one."""
        return f"Screen {self.display_index + 1}" if self.screens > 1 else ""

    @property
    def category_name(self) -> str:
        return self.category.name if self.category else "Uncategorised"

    @property
    def category_colour(self) -> str:
        return self.category.colour if self.category else "#5a6085"

    @property
    def why(self) -> str:
        """What to show under the frame when a rule chose its category."""
        return self.rule.describe() if self.rule else ""


@dataclass
class Hour:
    """One row of the sheet."""

    starts_at: datetime
    frames: list[Frame] = field(default_factory=list)
    active_seconds: float = 0.0
    observed_seconds: float = 0.0

    @property
    def label(self) -> str:
        return timezone.localtime(self.starts_at).strftime("%H:%M")

    @property
    def worked(self) -> str:
        return format_span(self.active_seconds)

    @property
    def newest_first(self) -> list[Frame]:
        return list(reversed(self.frames))

    @property
    def has_anything(self) -> bool:
        return bool(self.frames) or self.observed_seconds > 0

    @property
    def share_worked(self) -> float:
        return round(min(100.0, self.active_seconds * 100 / 3600), 2)

    @property
    def share_present(self) -> float:
        idle = max(0.0, self.observed_seconds - self.active_seconds)
        return round(min(100.0, idle * 100 / 3600), 2)

    @property
    def held(self) -> bool:
        return any(frame.suppressed for frame in self.frames)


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
        Each column fills from the bottom — worked time first, then time at
        the machine that was not working — so the two stack to the share of
        the hour the agent saw anything. Whatever is left unfilled is time
        nothing was recorded.
        """
        return [
            {
                "label": hour.label,
                "worked": hour.share_worked,
                "present": hour.share_present,
                "held": hour.held,
                "minutes": round(hour.active_seconds / 60),
            }
            for hour in self.hours
        ]

    @property
    def totals(self) -> list[dict[str, object]]:
        """Minutes per category across the day, largest first.

        Counted from the frames rather than from the intervals, so this says
        the same thing as the pictures beside it. A day whose summary
        disagreed with its own screenshots would be worse than no summary.
        """
        counts: dict[str, dict[str, object]] = {}
        for hour in self.hours:
            for frame in hour.frames:
                if frame.screenshot is None:
                    continue
                row = counts.setdefault(
                    frame.category_name,
                    {"name": frame.category_name, "colour": frame.category_colour, "frames": 0},
                )
                row["frames"] = int(row["frames"]) + 1  # type: ignore[call-overload]

        total = sum(int(row["frames"]) for row in counts.values()) or 1  # type: ignore[call-overload]
        ordered = sorted(counts.values(), key=lambda row: -int(row["frames"]))  # type: ignore[call-overload]
        for row in ordered:
            row["share"] = round(int(row["frames"]) * 100 / total, 1)  # type: ignore[call-overload]
        return ordered


def format_span(seconds: float) -> str:
    """A duration a person reads at a glance: 6h 12m, or 48m."""
    minutes = int(seconds // 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"


def sheet_for(device: Device, *, since: datetime) -> Sheet:
    """Build one day's sheet for one machine."""
    until = since + timedelta(days=1)
    rules = rules_for(device)

    groups = (
        CaptureGroup.objects.filter(device=device, captured_at__gte=since, captured_at__lt=until)
        .prefetch_related("screenshots__asset")
        .order_by("captured_at")
    )

    hours = [Hour(starts_at=since + timedelta(hours=index)) for index in range(24)]

    captured = 0
    suppressed = 0

    for group in groups:
        # Ordered by display so "Screen 1" is the primary and the numbering is
        # stable from one capture to the next.
        shots = sorted(group.screenshots.all(), key=lambda shot: shot.display_index)
        category, rule = categorise_window(group.foreground_process, group.foreground_title, rules)
        index = _hour_of(group.captured_at, since)
        screens = group.display_count or len(shots) or 1

        if shots:
            # One frame per display, so both monitors of a two-screen machine
            # are shown rather than only the first (which was the bug).
            for shot in shots:
                hours[index].frames.append(
                    Frame(
                        at=group.captured_at,
                        screenshot=shot,
                        screens=screens,
                        display_index=shot.display_index,
                        process=group.foreground_process,
                        category=category,
                        rule=rule,
                    )
                )
            captured += len(shots)
        else:
            # No picture: a privacy rule held it back, or the agent could not
            # photograph the screen. Still drawn, as one frame, so the gap is
            # explained rather than silent (constitution P3).
            held = group.get_suppressed_display() if group.suppressed else ""
            hours[index].frames.append(
                Frame(
                    at=group.captured_at,
                    screenshot=None,
                    screens=screens,
                    suppressed=held,
                    process=group.foreground_process,
                )
            )
            if group.suppressed:
                suppressed += 1

    for interval in ActivityInterval.objects.filter(
        device=device, started_at__lt=until, ended_at__gt=since
    ):
        _spread(interval, hours, since, until)

    return Sheet(
        device=device,
        day=since,
        hours=hours,
        captures=captured,
        suppressed=suppressed,
    )


def _hour_of(moment: datetime, since: datetime) -> int:
    """Which hour a moment belongs to, clamped inside the day."""
    elapsed = (timezone.localtime(moment) - timezone.localtime(since)).total_seconds()
    return max(0, min(23, int(elapsed // 3600)))


def _spread(
    interval: ActivityInterval, hours: list[Hour], since: datetime, until: datetime
) -> None:
    """Add an interval's seconds to every hour it touches.

    Split rather than attributed to the hour it started in. An interval that
    runs from 09:40 to 10:20 is forty minutes of two different hours, and
    putting all of it in the first would make one hour claim more time than
    it has room for.
    """
    start = max(interval.started_at, since)
    end = min(interval.ended_at, until)
    working = interval.kind == IntervalKind.FOREGROUND

    cursor = start
    while cursor < end:
        index = _hour_of(cursor, since)
        boundary = since + timedelta(hours=index + 1)
        slice_end = min(end, boundary)
        seconds = (slice_end - cursor).total_seconds()

        hours[index].observed_seconds += seconds
        if working:
            hours[index].active_seconds += seconds

        cursor = slice_end
