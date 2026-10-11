"""A day, described by rules somebody wrote down.

This module answers "three hours coding, four hours browsing, three hours
nothing" and it has one hard requirement, from `specs/spec.md` FR-T1: the
answer has to add up. Every second of the window is in exactly one row —
categorised, uncategorised, unattended, or no data at all — and the rows sum
to the elapsed time. A summary that quietly dropped the awkward parts would be
a more flattering number and a less true one, and it is a statement about a
real person's working day.

Four kinds of row, kept apart on purpose:

  category      Foreground time a rule claimed. The rule is named beside it.
  uncategorised Foreground time no rule claimed. Never folded into anything.
  unattended    Idle, locked, paused, or foreground the agent could not see.
                Never categorised: "not at the keyboard" is an observation,
                and putting it in a bucket with a name would make it a verdict.
  no data       Time no interval covers, because the agent was not running.

Nothing here infers. A category is applied only where an administrator's rule
matched, and the matched rule travels with the time it claimed so a supervisor
reading a number can see the reason for it (`specs/constitution.md` P4).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.utils import timezone

from apps.activity.models import ActivityInterval, Category, CategoryRule, IntervalKind
from apps.devices.models import Device

# What the rows that are not categories look like on the timeline. Deliberately
# drab: the colours an administrator chose should be the ones that stand out.
UNCATEGORISED_COLOUR = "#9aa5b1"
NO_DATA_COLOUR = "#e6e9ec"
UNATTENDED_COLOURS: dict[str, str] = {
    IntervalKind.IDLE: "#c7cfd8",
    IntervalKind.LOCKED: "#aab4bf",
    IntervalKind.PAUSED: "#e3c78a",
    IntervalKind.UNKNOWN: "#bfc7d1",
}

NO_DATA_LABEL = "No data"
UNCATEGORISED_LABEL = "Uncategorised"


@dataclass
class Row:
    """One line of the summary, and one colour on the timeline."""

    label: str
    colour: str
    seconds: float
    # "category", "uncategorised", "unattended" or "no_data". The page treats
    # them differently and a reader has to be able to tell them apart.
    kind: str
    # Which rule claimed this time, and how much each claimed. Empty for every
    # row that is not a category, because nothing claimed those.
    reasons: dict[str, float] = field(default_factory=dict)

    @property
    def minutes(self) -> int:
        return round(self.seconds / 60)

    # What fraction of the window this row is, as a percentage. Set once the
    # whole day is counted, because a row cannot know the total while it is
    # still being added to.
    share: float = 0.0

    def reason_lines(self) -> list[dict[str, object]]:
        """The rules behind this row, biggest claim first."""
        return [
            {"rule": rule, "minutes": round(seconds / 60)}
            for rule, seconds in sorted(self.reasons.items(), key=lambda item: -item[1])
        ]


@dataclass
class Segment:
    """One block of the timeline strip, placed as a percentage of the day."""

    label: str
    colour: str
    left: float
    width: float
    starts_at: datetime
    seconds: float

    @property
    def minutes(self) -> int:
        return round(self.seconds / 60)


@dataclass
class DaySummary:
    rows: list[Row]
    segments: list[Segment]
    elapsed_seconds: float
    # True once an administrator has written any rules at all. Without it the
    # page cannot tell "nothing matched" from "nobody has said what matters
    # yet", and those need different sentences.
    has_rules: bool

    @property
    def elapsed_minutes(self) -> int:
        return round(self.elapsed_seconds / 60)

    @property
    def accounted_seconds(self) -> float:
        return sum(row.seconds for row in self.rows)

    def adds_up(self) -> bool:
        """Whether the rows account for the window, to the second.

        Asserted by the tests rather than only believed. FR-T1 is the one
        promise this page makes.
        """
        return abs(self.accounted_seconds - self.elapsed_seconds) < 1.0


def rules_for(device: Device) -> list[CategoryRule]:
    """Every rule that may speak about this device, in the order they are tried.

    Scoped to the device's own organization. Two organizations' notions of
    what counts as work have nothing to do with each other, and a rule leaking
    across would be a wrong statement about somebody rather than a wrong
    colour.
    """
    return list(
        CategoryRule.objects.filter(category__organization=device.organization)
        .select_related("category")
        .order_by("category__position", "category__name", "position", "pk")
    )


def categorise_window(
    process: str, title: str, rules: list[CategoryRule]
) -> tuple[Category | None, CategoryRule | None]:
    """The first rule that claims this window, and its category.

    First match wins, and the order is the administrator's: category position,
    then rule position. Deliberately not "best match" or "most specific" —
    those need a definition of specific that nobody writing a rule would
    guess, and the point of this feature is that the answer is predictable.

    Takes a process and a title rather than a row, so a screenshot and a
    stretch of time are categorised by exactly the same pass.
    """
    for rule in rules:
        if rule.matches(process, title):
            return rule.category, rule
    return None, None


def categorise(
    interval: ActivityInterval, rules: list[CategoryRule]
) -> tuple[Category | None, CategoryRule | None]:
    """The category for one interval.

    Only foreground intervals are categorised. Idle, locked and unobservable
    time is an observation about a person, not an activity, and putting it in
    a bucket with a name would make it a verdict.
    """
    if not interval.is_working_time:
        return None, None
    return categorise_window(interval.foreground_process, interval.foreground_title, rules)


def summarise_day(device: Device, *, since: datetime, until: datetime) -> DaySummary:
    """Account for every second between two times.

    `until` is clamped to now, so today reads as the hours that have actually
    happened rather than as a day that is mostly missing.
    """
    # Two spans, and they are different on purpose. The rows account for time
    # that has actually happened, so they stop at now. The strip is a clock
    # face and spans the whole window, so the hour marks under it stay true
    # and the rest of today reads as not yet rather than as missing.
    span = max(1.0, (until - since).total_seconds())
    until = min(until, timezone.now())
    elapsed = max(0.0, (until - since).total_seconds())

    rules = rules_for(device)
    intervals = list(
        ActivityInterval.objects.filter(
            device=device, started_at__lt=until, ended_at__gt=since
        ).order_by("started_at")
    )

    rows: dict[str, Row] = {}
    segments: list[Segment] = []
    cursor = since

    for interval in intervals:
        start = max(interval.started_at, since)
        end = min(interval.ended_at, until)
        seconds = (end - start).total_seconds()
        if seconds <= 0:
            continue

        # Anything the intervals do not cover is a hole, and a hole is a fact.
        # Emitted here rather than inferred later so the strip and the rows
        # cannot disagree about where the agent was not running.
        if start > cursor:
            _add(rows, _no_data_row(), (start - cursor).total_seconds())
            segments.append(_segment(NO_DATA_LABEL, NO_DATA_COLOUR, cursor, start, since, span))

        category, rule = categorise(interval, rules)
        if category is not None and rule is not None:
            row = Row(label=category.name, colour=category.colour, seconds=0.0, kind="category")
            _add(rows, row, seconds, reason=rule.describe())
            label, colour = category.name, category.colour
        elif interval.is_working_time:
            _add(
                rows, Row(UNCATEGORISED_LABEL, UNCATEGORISED_COLOUR, 0.0, "uncategorised"), seconds
            )
            label, colour = UNCATEGORISED_LABEL, UNCATEGORISED_COLOUR
        else:
            label = interval.get_kind_display()
            colour = UNATTENDED_COLOURS.get(interval.kind, UNCATEGORISED_COLOUR)
            _add(rows, Row(label, colour, 0.0, "unattended"), seconds)

        segments.append(_segment(label, colour, start, end, since, span))
        cursor = max(cursor, end)

    if cursor < until:
        _add(rows, _no_data_row(), (until - cursor).total_seconds())
        segments.append(_segment(NO_DATA_LABEL, NO_DATA_COLOUR, cursor, until, since, span))

    counted = _ordered(rows)
    for row in counted:
        row.share = round(row.seconds * 100 / elapsed, 3) if elapsed else 0.0

    return DaySummary(
        rows=counted,
        segments=segments,
        elapsed_seconds=elapsed,
        has_rules=bool(rules),
    )


def _no_data_row() -> Row:
    return Row(NO_DATA_LABEL, NO_DATA_COLOUR, 0.0, "no_data")


def _add(rows: dict[str, Row], row: Row, seconds: float, *, reason: str = "") -> None:
    existing = rows.setdefault(row.label, row)
    existing.seconds += seconds
    if reason:
        existing.reasons[reason] = existing.reasons.get(reason, 0.0) + seconds


def _segment(
    label: str, colour: str, start: datetime, end: datetime, since: datetime, span: float
) -> Segment:
    seconds = (end - start).total_seconds()
    return Segment(
        label=label,
        colour=colour,
        left=round((start - since).total_seconds() * 100 / span, 4),
        width=round(seconds * 100 / span, 4),
        starts_at=start,
        seconds=seconds,
    )


def _ordered(rows: dict[str, Row]) -> list[Row]:
    """Categories first and largest first, then the rows that are not a verdict.

    Uncategorised, unattended and no data sit at the end in that order and
    never at the top, because they are the parts of the day the rules do not
    describe and burying them among the categories would read as though they
    had been accounted for.
    """
    rank = {"category": 0, "uncategorised": 1, "unattended": 2, "no_data": 3}
    return sorted(rows.values(), key=lambda row: (rank[row.kind], -row.seconds, row.label))


def day_window(day: datetime) -> tuple[datetime, datetime]:
    """Midnight to midnight, in the server's timezone."""
    return day, day + timedelta(days=1)
