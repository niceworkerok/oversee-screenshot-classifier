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

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from django.db.models import Count
from django.utils import timezone

from apps.activity.categories import categorise_window, rules_for
from apps.activity.models import ActivityInterval, Category, CategoryRule, IntervalKind
from apps.captures.models import CaptureGroup, ClassificationStatus, ImageAsset, Screenshot
from apps.devices.models import Device

# How many capture moments the detail strip shows at once. The band and the
# totals still cover the whole window; only the thumbnails are paged, because a
# busy day holds thousands and loading them all at once is slow and, past about
# a thousand, more than SQLite will build a single query for.
PAGE_SIZE = 200


@dataclass
class Frame:
    """One capture moment, with all of its displays shown together.

    One frame per moment, not per display: a two-monitor machine produces one
    frame holding both screens, shown side by side as a single wider thumbnail
    with one time and one label, rather than two separate frames. The displays
    share the moment's timestamp and category.
    """

    at: datetime
    # The moment's displays, in display order. Empty when the moment was
    # recorded without a picture (a privacy rule, or a screen that could not be
    # photographed), in which case `suppressed` says why.
    shots: list[Screenshot] = field(default_factory=list)
    screens: int = 1
    suppressed: str = ""
    process: str = ""
    category: Category | None = None
    rule: CategoryRule | None = None

    @property
    def label(self) -> str:
        return timezone.localtime(self.at).strftime("%H:%M")

    @property
    def has_image(self) -> bool:
        return bool(self.shots)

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

    # The screen classifier's guess (specs/spec.md FR-K2). Shown beside the
    # rule's colour, never in place of the rules behind the band and totals:
    # it describes a picture and measures nobody (FR-K3).

    @property
    def guessed_shot(self) -> Screenshot | None:
        """The screen the badge speaks for: the one with the active window."""
        for shot in self.shots:
            if shot.is_foreground_display:
                return shot
        return self.shots[0] if self.shots else None

    @property
    def guess(self) -> str:
        """The classifier's top category for that screen, or "" if there is none."""
        shot = self.guessed_shot
        if shot is None or shot.asset.classification_status != ClassificationStatus.DONE:
            return ""
        return shot.asset.classification_top

    @property
    def guess_failed(self) -> bool:
        shot = self.guessed_shot
        return shot is not None and shot.asset.classification_status == ClassificationStatus.FAILED

    @property
    def hovers(self) -> list[tuple[Screenshot, str]]:
        """Each screen with its own scores, for the text shown on hover."""
        return [(shot, guess_summary(shot.asset)) for shot in self.shots]


def guess_summary(asset: ImageAsset) -> str:
    """The classifier's scores as one line, labelled as a guess (FR-K2).

    Highest first. sorted() is stable, so equal scores keep the order the
    classifier sent them in, the same order that decided the top category.
    """
    if not asset.classification_status:
        return "Not classified yet"
    if asset.classification_status == ClassificationStatus.FAILED:
        return "Automatic guess from the picture: the classifier could not read it"
    scores = asset.classification_scores or {}
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    listed = " · ".join(f"{name} {round(score * 100)}%" for name, score in ranked)
    return f"Automatic guess from the picture: {listed}"


@dataclass
class Hour:
    """One row of the sheet."""

    starts_at: datetime
    frames: list[Frame] = field(default_factory=list)
    active_seconds: float = 0.0
    observed_seconds: float = 0.0
    # Set over the whole window, not derived from the loaded frames, because a
    # held-back moment may be off the current page.
    held: bool = False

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
    def share_worked(self) -> float:
        return round(min(100.0, self.active_seconds * 100 / 3600), 2)

    @property
    def share_present(self) -> float:
        idle = max(0.0, self.observed_seconds - self.active_seconds)
        return round(min(100.0, idle * 100 / 3600), 2)


@dataclass
class Sheet:
    """A whole window, as the page renders it.

    The band and the totals describe the whole window; the detail strip shows
    one page of its capture moments, newest first. `total` is how many moments
    the window holds, `shown` how many are on this page, and `has_next` whether
    an older page exists.
    """

    device: Device
    day: datetime
    hours: list[Hour]
    captures: int
    suppressed: int
    totals: list[dict[str, object]]
    total: int = 0
    shown: int = 0
    offset: int = 0
    limit: int = PAGE_SIZE
    has_next: bool = False

    @property
    def active_seconds(self) -> float:
        return sum(hour.active_seconds for hour in self.hours)

    @property
    def worked(self) -> str:
        return format_span(self.active_seconds)

    @property
    def has_prev(self) -> bool:
        return self.offset > 0

    @property
    def page(self) -> int:
        return self.offset // self.limit + 1

    @property
    def ribbon(self) -> list[dict[str, object]]:
        """The whole window as one band, a column per hour.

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


def format_span(seconds: float) -> str:
    """A duration a person reads at a glance: 6h 12m, or 48m."""
    minutes = int(seconds // 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"


def sheet_for(device: Device, *, since: datetime, offset: int = 0, limit: int = PAGE_SIZE) -> Sheet:
    """Build one window's sheet for one machine, a page of its captures at a time.

    The detail strip holds the `limit` most recent moments from `offset`,
    because a busy day has thousands and loading them all is slow and, past
    about a thousand, more than SQLite will build a query for. The band and the
    totals still describe the whole window — they are counted, not drawn from
    the loaded pictures — so the summary stays honest while the thumbnails page.
    """
    until = since + timedelta(days=1)
    rules = rules_for(device)
    hours = [Hour(starts_at=since + timedelta(hours=index)) for index in range(24)]

    window = CaptureGroup.objects.filter(
        device=device, captured_at__gte=since, captured_at__lt=until
    )

    # The page of detail moments: the most recent `limit` from `offset`, newest
    # first. One extra is fetched to learn whether an older page exists; the
    # IN this prefetch builds is now bounded by the page size, so it can never
    # outgrow SQLite's expression limit however many captures the window holds.
    page = list(
        window.order_by("-captured_at").prefetch_related("screenshots__asset")[
            offset : offset + limit + 1
        ]
    )
    has_next = len(page) > limit
    page = page[:limit]

    # Built oldest-first within each hour; the template reverses to newest-first.
    for group in sorted(page, key=lambda item: item.captured_at):
        # Ordered by display so the primary screen is first and the order is
        # stable from one capture to the next.
        shots = sorted(group.screenshots.all(), key=lambda shot: shot.display_index)
        category, rule = categorise_window(group.foreground_process, group.foreground_title, rules)
        index = _hour_of(group.captured_at, since)
        # The number of screens actually shown in this thumbnail — what the
        # layout widens for and the label counts — not how many were attached.
        screens = len(shots) if shots else (group.display_count or 1)

        # One frame per moment holding every display, so a two-monitor machine
        # shows both screens as a single wide thumbnail. When there is no
        # picture the moment is still drawn, explained rather than silent (P3).
        held = "" if shots else (group.get_suppressed_display() if group.suppressed else "")
        hours[index].frames.append(
            Frame(
                at=group.captured_at,
                shots=shots,
                screens=screens,
                suppressed=held,
                process=group.foreground_process,
                category=category if shots else None,
                rule=rule if shots else None,
            )
        )

    # The band and totals cover the whole window, counted rather than drawn from
    # the loaded page. Worked time comes from the agent's foreground-activity
    # intervals, where it reported them.
    for interval in ActivityInterval.objects.filter(
        device=device, started_at__lt=until, ended_at__gt=since
    ):
        _spread(interval, hours, since, until)

    # The band's height is the capture density — the reliable signal that the
    # machine was in use — not the activity intervals, which are sparse on some
    # machines and left the band empty even on a day full of screenshots. In one
    # pass over the window: count real captures per hour, and mark the hours a
    # picture was held back. Worked time is then clamped to sit within the
    # captured time so the cyan can never overrun the column.
    interval_seconds = device.capture_interval_seconds or 60
    per_hour: Counter[int] = Counter()
    for captured_at, suppressed in window.values_list("captured_at", "suppressed"):
        index = _hour_of(captured_at, since)
        if suppressed:
            hours[index].held = True
        else:
            per_hour[index] += 1
    for index, hour in enumerate(hours):
        hour.observed_seconds = min(3600.0, per_hour[index] * interval_seconds)
        hour.active_seconds = min(hour.active_seconds, hour.observed_seconds)

    return Sheet(
        device=device,
        day=since,
        hours=hours,
        captures=Screenshot.objects.filter(
            device=device, captured_at__gte=since, captured_at__lt=until
        ).count(),
        suppressed=window.exclude(suppressed="").count(),
        totals=_totals_for(window, rules),
        total=window.count(),
        shown=len(page),
        offset=offset,
        limit=limit,
        has_next=has_next,
    )


def _totals_for(window: Any, rules: Any) -> list[dict[str, object]]:
    """Screenshots per category across the whole window, largest first.

    Counted from a grouped query over (process, title) rather than the loaded
    page, so the summary covers the whole window even though only a page of
    thumbnails is shown. Still per-screenshot — a two-monitor moment counts as
    the two pictures it is — so it agrees with the detail strip.
    """
    counts: dict[str, dict[str, object]] = {}
    combos = (
        window.values("foreground_process", "foreground_title")
        .annotate(shots=Count("screenshots"))
        .filter(shots__gt=0)
    )
    for combo in combos:
        category, _ = categorise_window(
            combo["foreground_process"], combo["foreground_title"], rules
        )
        name = category.name if category else "Uncategorised"
        colour = category.colour if category else "#5a6085"
        row = counts.setdefault(name, {"name": name, "colour": colour, "frames": 0})
        row["frames"] = int(row["frames"]) + int(combo["shots"])  # type: ignore[call-overload]

    total = sum(int(row["frames"]) for row in counts.values()) or 1  # type: ignore[call-overload]
    ordered = sorted(counts.values(), key=lambda row: -int(row["frames"]))  # type: ignore[call-overload]
    for row in ordered:
        row["share"] = round(int(row["frames"]) * 100 / total, 1)  # type: ignore[call-overload]
    return ordered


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
