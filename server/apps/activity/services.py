"""Accepting a batch of activity intervals.

The shape of this is driven by one decision: a batch is not all-or-nothing.

An agent that has been offline sends its backlog, and one bad interval in five
hundred must not block the other four hundred and ninety-nine. So each interval
is judged on its own and the response says what happened to each. The agent
deletes what was accepted or already stored, and drops what was refused.

The refusals are the interesting part. A duplicate is normal — it is what a
replayed batch looks like, and it is not an error. An overlap is not normal: two
intervals covering the same second would double-count that second, and
`specs/spec.md` FR-T1 requires the day's intervals to sum to elapsed wall-clock
time with no unattributed remainder. A total that is wrong about a real
person's day is worse than a missing interval, so an overlap is refused and the
agent is told which interval it collided with.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import structlog
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.activity.models import MAX_INTERVAL_DURATION, ActivityInterval, IntervalKind
from apps.captures.models import MAX_CLOCK_SKEW_AHEAD
from apps.devices.models import Device

logger = structlog.get_logger("oversee.activity")


class IntervalOutcome:
    """What happened to one interval in a batch.

    Stored as plain strings because they travel to the agent in the response
    and are branched on there.
    """

    STORED = "stored"
    DUPLICATE = "duplicate"
    REJECTED = "rejected"


class IntervalRejection:
    """Why an interval was refused. These are the agent's contract."""

    ENDS_BEFORE_IT_STARTS = "ends_before_it_starts"
    TOO_LONG = "too_long"
    FROM_THE_FUTURE = "from_the_future"
    OVERLAPS_ANOTHER = "overlaps_another"
    CONFLICTS_WITH_STORED = "conflicts_with_stored"


@dataclass(frozen=True)
class IntervalResult:
    """The verdict on one interval, as the agent will read it."""

    client_interval_id: Any
    outcome: str
    code: str = ""
    detail: str = ""


@dataclass(frozen=True)
class BatchResult:
    """The verdict on a whole batch."""

    results: list[IntervalResult]

    @property
    def stored(self) -> int:
        return sum(1 for r in self.results if r.outcome == IntervalOutcome.STORED)

    @property
    def duplicates(self) -> int:
        return sum(1 for r in self.results if r.outcome == IntervalOutcome.DUPLICATE)

    @property
    def rejected(self) -> list[IntervalResult]:
        return [r for r in self.results if r.outcome == IntervalOutcome.REJECTED]


def _same_interval(stored: ActivityInterval, candidate: dict[str, Any]) -> bool:
    """Whether a stored interval is the one being sent again.

    Compared on the facts that matter rather than every field, so a replay that
    carries a corrected timezone is still a replay.
    """
    return (
        stored.started_at == candidate["started_at"]
        and stored.ended_at == candidate["ended_at"]
        and stored.kind == candidate["kind"]
    )


def _check_shape(candidate: dict[str, Any], *, now: datetime) -> IntervalResult | None:
    """Refuse an interval that cannot be a measurement. None means it is fine."""
    client_id = candidate["client_interval_id"]
    started_at = candidate["started_at"]
    ended_at = candidate["ended_at"]

    if ended_at <= started_at:
        return IntervalResult(
            client_id,
            IntervalOutcome.REJECTED,
            IntervalRejection.ENDS_BEFORE_IT_STARTS,
            "An interval must end after it starts.",
        )

    if ended_at - started_at > MAX_INTERVAL_DURATION:
        return IntervalResult(
            client_id,
            IntervalOutcome.REJECTED,
            IntervalRejection.TOO_LONG,
            f"An interval may not be longer than {MAX_INTERVAL_DURATION}.",
        )

    if started_at > now + MAX_CLOCK_SKEW_AHEAD:
        return IntervalResult(
            client_id,
            IntervalOutcome.REJECTED,
            IntervalRejection.FROM_THE_FUTURE,
            "That interval starts too far in the future. Check the workstation clock.",
        )

    return None


def _find_overlap(
    device: Device, candidate: dict[str, Any], *, within_batch: list[dict[str, Any]]
) -> dict[str, Any] | ActivityInterval | None:
    """The interval this one collides with, if any.

    Both already-stored intervals and earlier intervals in the same batch are
    checked. Only checking the database would let a single request store its own
    overlapping pair, which is the easiest way for a buggy agent to double-count
    an hour.

    Two intervals overlap when each starts before the other ends. Touching ends
    do not overlap: an interval ending at 10:00:00 and the next starting at
    10:00:00 describe a handover, not a shared second, and treating that as a
    collision would refuse every normal sequence an agent produces.
    """
    started_at = candidate["started_at"]
    ended_at = candidate["ended_at"]

    for earlier in within_batch:
        if earlier["started_at"] < ended_at and started_at < earlier["ended_at"]:
            return earlier

    return (
        ActivityInterval.objects.filter(
            device=device, started_at__lt=ended_at, ended_at__gt=started_at
        )
        .order_by("started_at")
        .first()
    )


def ingest_intervals(device: Device, intervals: list[dict[str, Any]]) -> BatchResult:
    """Store a batch of intervals, judging each on its own.

    Safe to call twice with the same batch: an interval whose identifier is
    already stored is reported as a duplicate and nothing is written, which is
    what lets an agent resend a batch whose response it never saw.
    """
    now = timezone.now()
    results: list[IntervalResult] = []
    accepted: list[dict[str, Any]] = []

    # One query for the whole batch rather than one per interval. A backlog of
    # five hundred intervals would otherwise cost five hundred round trips
    # before anything was written.
    existing = {
        interval.client_interval_id: interval
        for interval in ActivityInterval.objects.filter(
            device=device,
            client_interval_id__in=[c["client_interval_id"] for c in intervals],
        )
    }

    seen_in_batch: set[Any] = set()

    for candidate in intervals:
        client_id = candidate["client_interval_id"]

        # A duplicate inside one request. The first copy is judged; the rest are
        # replays of it, which is what a retrying agent that appended to its own
        # batch produces.
        if client_id in seen_in_batch:
            results.append(IntervalResult(client_id, IntervalOutcome.DUPLICATE))
            continue
        seen_in_batch.add(client_id)

        stored = existing.get(client_id)
        if stored is not None:
            if _same_interval(stored, candidate):
                results.append(IntervalResult(client_id, IntervalOutcome.DUPLICATE))
            else:
                # The same identifier naming different time is not a replay. The
                # agent is confused, and silently keeping either version would
                # make the day's total depend on which request arrived first.
                results.append(
                    IntervalResult(
                        client_id,
                        IntervalOutcome.REJECTED,
                        IntervalRejection.CONFLICTS_WITH_STORED,
                        "An interval with that identifier is already stored with different times.",
                    )
                )
            continue

        bad_shape = _check_shape(candidate, now=now)
        if bad_shape is not None:
            results.append(bad_shape)
            continue

        collision = _find_overlap(device, candidate, within_batch=accepted)
        if collision is not None:
            results.append(
                IntervalResult(
                    client_id,
                    IntervalOutcome.REJECTED,
                    IntervalRejection.OVERLAPS_ANOTHER,
                    "That interval overlaps one already reported for this device.",
                )
            )
            continue

        accepted.append(candidate)
        results.append(IntervalResult(client_id, IntervalOutcome.STORED))

    _write(device, accepted)

    batch = BatchResult(results)
    logger.info(
        "activity_intervals_ingested",
        device_id=str(device.pk),
        sent=len(intervals),
        stored=batch.stored,
        duplicates=batch.duplicates,
        rejected=len(batch.rejected),
    )
    return batch


def _write(device: Device, accepted: list[dict[str, Any]]) -> None:
    """Store the intervals that survived judgement.

    One transaction, because a partially written batch would leave the agent
    unable to tell which of its intervals it may delete.
    """
    if not accepted:
        return

    rows = [
        ActivityInterval(
            device=device,
            client_interval_id=candidate["client_interval_id"],
            kind=candidate["kind"],
            started_at=candidate["started_at"],
            ended_at=candidate["ended_at"],
            device_timezone=candidate.get("device_timezone", "UTC"),
            foreground_process=candidate.get("foreground_process", ""),
            foreground_title=candidate.get("foreground_title", ""),
        )
        for candidate in accepted
    ]

    try:
        with transaction.atomic():
            ActivityInterval.objects.bulk_create(rows)
    except IntegrityError:
        # The unique constraint is the backstop for two requests racing with
        # the same identifier. The read above cannot see a row another request
        # has not committed yet, so the database has the final say and the
        # batch is retried one row at a time to keep the rest.
        logger.info("activity_batch_raced", device_id=str(device.pk), rows=len(rows))
        for row in rows:
            try:
                with transaction.atomic():
                    row.save()
            except IntegrityError:
                continue


def observed_duration(
    device: Device, *, since: datetime, until: datetime, kind: str | None = None
) -> timedelta:
    """How much observed time a device reported in a window.

    Clipped to the window, so an interval that straddles the boundary
    contributes only the part inside it. Without that, a day's total could
    exceed the day.
    """
    query = ActivityInterval.objects.filter(device=device, started_at__lt=until, ended_at__gt=since)
    if kind is not None:
        query = query.filter(kind=kind)

    total = timedelta()
    for interval in query:
        start = max(interval.started_at, since)
        end = min(interval.ended_at, until)
        total += end - start
    return total


def unobserved_duration(device: Device, *, since: datetime, until: datetime) -> timedelta:
    """How much of a window no interval covers at all: the gaps.

    Reported as itself rather than folded into idle, because "the agent was not
    running" and "they were present but inactive" are different facts about a
    person's day (specs/spec.md FR-T3).
    """
    covered = observed_duration(device, since=since, until=until)
    return max(timedelta(), (until - since) - covered)


__all__ = [
    "BatchResult",
    "IntervalKind",
    "IntervalOutcome",
    "IntervalRejection",
    "IntervalResult",
    "ingest_intervals",
    "observed_duration",
    "unobserved_duration",
]
