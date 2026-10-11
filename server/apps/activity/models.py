"""What a workstation was observably doing, and for how long.

One model, and the choice it embodies is the whole point of this app.

An interval is *closed*: it has a start and an end, both decided by the agent
before it is sent. The alternative, which `specs/design.md` §3 describes as
`ActivityEvent`, is to report edges — "went idle at 10:03", "came back at
10:11" — and have the server pair them. Pairing is where that approach breaks.
An agent that is killed between the two edges leaves an interval that never
closes, a lost batch leaves an orphan edge, and the server has to guess which
of two unmatched starts a later end belongs to. Every one of those guesses
lands in somebody's working day. A closed interval is self-sufficient: it
either arrived or it did not, and what arrived is never ambiguous.

That matters because of what these rows are for. `specs/spec.md` FR-T1 requires
that the reported durations sum to elapsed wall-clock time with no
unattributed remainder, so a day can be shown as "3h coding, 4h browsing, 1h
idle" and have those figures mean something. Overlapping intervals would
double-count and a dangling edge would vanish, and either way the total would
be wrong about a real person.

Nothing here is inferred from pixels. The kind, the process name and the window
title are observations the agent made of the operating system
(`specs/spec.md` FR-T1), and the categories a supervisor eventually sees are
produced from them by rules an administrator can read and edit (FR-T2). This
app stores the observations only; it does not categorise.
"""

from __future__ import annotations

from datetime import timedelta
from fnmatch import fnmatch
from typing import ClassVar

from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone

# An interval longer than this is not a measurement, it is a bug. A machine
# left switched on overnight legitimately produces a long idle interval, so the
# ceiling has to be generous; a day is the point past which the agent has
# clearly stopped closing intervals at all.
MAX_INTERVAL_DURATION = timedelta(hours=24)

# Batches are capped so one request cannot hold a month of backlog
# (specs/design.md §4.1).
MAX_INTERVALS_PER_BATCH = 500


class IntervalKind(models.TextChoices):
    """What the workstation was doing for the length of an interval.

    Four kinds, and the distinctions between the last three are deliberate.
    Idle, locked and unobservable are all "not working", but they are
    different facts about a person's day and folding them together would hide
    which one happened (specs/spec.md FR-T3).

    There was a fifth, `paused`, until pausing was removed from the product on
    2026-10-11. No row ever used it, so it is deleted rather than kept.

    `UNKNOWN` is for time the agent was running but could not see the
    foreground — a UAC prompt or another secure desktop. It is not the same as
    a gap: a gap is time no interval covers at all, which means the agent was
    not running, and the two must stay distinguishable because "we were there
    and could not look" and "we were not there" are different.
    """

    FOREGROUND = "foreground", "Application in foreground"
    IDLE = "idle", "Present but no input"
    LOCKED = "locked", "Session locked"
    UNKNOWN = "unknown", "Foreground could not be observed"


class ActivityInterval(models.Model):
    """One closed stretch of observed activity on one device."""

    # Chosen by the agent, which is what makes a replayed batch safe: the same
    # identifier arriving twice is recognised as the same interval rather than
    # stored again (specs/plan.md V09).
    client_interval_id = models.UUIDField(
        help_text="The agent's identifier for this interval. Unique per device."
    )

    device = models.ForeignKey(
        "devices.Device",
        on_delete=models.CASCADE,
        related_name="activity_intervals",
    )

    kind = models.CharField(max_length=20, choices=IntervalKind.choices)
    started_at = models.DateTimeField(help_text="When the interval began, in UTC.")
    ended_at = models.DateTimeField(help_text="When it ended, in UTC. Always after the start.")
    received_at = models.DateTimeField(
        default=timezone.now,
        editable=False,
        help_text="When the server accepted it. Kept separately so a wrong agent clock is visible.",
    )
    # Stored rather than read from the device, because a laptop that travels
    # changes zone and a day has to be counted in the zone it was worked in.
    device_timezone = models.CharField(max_length=64, default="UTC")

    # Set for a foreground interval and blank for every other kind. The window
    # title is what rules match on for applications that host many things, such
    # as a browser, which is why it is kept alongside the process name.
    foreground_process = models.CharField(max_length=200, blank=True)
    foreground_title = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering: ClassVar[list[str]] = ["-started_at"]
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["device", "client_interval_id"],
                name="one_interval_per_client_id_per_device",
            ),
            # Per device, not globally: two agents independently choosing the
            # same identifier is a coincidence, not a conflict, and a global
            # constraint would let one device's choice refuse another's data.
            models.CheckConstraint(
                condition=models.Q(ended_at__gt=models.F("started_at")),
                name="interval_ends_after_it_starts",
            ),
        ]
        indexes: ClassVar[list] = [
            # The day query: one device, one window of time, in order.
            models.Index(fields=["device", "-started_at"], name="interval_device_recent"),
            # Attribution groups by process across a day.
            models.Index(fields=["foreground_process", "started_at"], name="interval_process_time"),
        ]

    def __str__(self) -> str:
        label = self.foreground_process or self.kind
        return f"{self.device_id} {label} for {self.duration_seconds:.0f}s"

    @property
    def duration(self) -> timedelta:
        return self.ended_at - self.started_at

    @property
    def duration_seconds(self) -> float:
        return self.duration.total_seconds()

    @property
    def is_working_time(self) -> bool:
        """Whether this interval is a person using the machine.

        Said once here rather than repeated by every caller. It is not a
        judgement about whether the work was useful — that is what the
        administrator's rules decide, and they only ever see foreground
        intervals.
        """
        return self.kind == IntervalKind.FOREGROUND


class MatchField(models.TextChoices):
    """What a rule looks at.

    Two fields, because one is not enough for a browser. Every tab of Chrome
    is the same process, so a rule that could only see process names would put
    documentation and a card game in the same bucket and be unarguable about
    it.
    """

    PROCESS = "process", "Application file name"
    TITLE = "title", "Window title"


class Category(models.Model):
    """A name an administrator gives to some of the day.

    This is the whole of the product's opinion about what time was worth, and
    it is deliberately not the product's opinion at all: an administrator
    writes the names and the rules, both are readable, and the rule that
    claimed a stretch of time is shown next to it. Nothing here scores, ranks
    or infers (`specs/constitution.md` P4, `specs/spec.md` FR-T2).

    Categories cover only foreground intervals. Idle, locked and paused time is
    never categorised, because "not at the keyboard" is an observation and
    putting it in a bucket called anything would make it a judgement.
    """

    organization = models.ForeignKey(
        "org.Organization",
        on_delete=models.CASCADE,
        related_name="categories",
    )
    name = models.CharField(max_length=60)
    colour = models.CharField(
        max_length=7,
        default="#6b7280",
        validators=[RegexValidator(r"^#[0-9a-fA-F]{6}$", "Six hex digits after a #.")],
        help_text="How this shows on the timeline, as #rrggbb.",
    )
    # Decides which rule wins when two match. Shown to the administrator for
    # that reason rather than hidden as an implementation detail.
    position = models.PositiveIntegerField(
        default=100,
        help_text="Lower numbers are checked first. The first rule that matches wins.",
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        verbose_name_plural = "categories"
        ordering: ClassVar[list[str]] = ["position", "name"]
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["organization", "name"], name="one_category_name_per_organization"
            ),
        ]

    def __str__(self) -> str:
        return self.name


class CategoryRule(models.Model):
    """One readable reason a stretch of time landed in a category.

    A glob rather than a regular expression, and that is a decision about who
    writes these. `chrome.exe` matches that application and nothing else;
    `*youtube*` matches any window whose title mentions it. An administrator
    can read both and predict what they will do, which is the property that
    matters when the output is a statement about somebody's working day.

    Matching is case-insensitive, because window titles are not consistent
    about it and a rule that silently missed half a day would be worse than no
    rule at all.
    """

    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="rules")
    field = models.CharField(max_length=10, choices=MatchField.choices, default=MatchField.PROCESS)
    pattern = models.CharField(
        max_length=200,
        help_text="Matched with * as a wildcard, ignoring case. For example "
        "chrome.exe, or *invoice* for a window title.",
    )
    position = models.PositiveIntegerField(default=100)

    class Meta:
        ordering: ClassVar[list[str]] = ["position", "pk"]
        constraints: ClassVar[list] = [
            models.UniqueConstraint(
                fields=["category", "field", "pattern"], name="one_rule_per_pattern_per_category"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_field_display()} matches {self.pattern}"

    def describe(self) -> str:
        """What to show beside the time this rule claimed."""
        noun = "application" if self.field == MatchField.PROCESS else "window title"
        return f"{noun} matches {self.pattern}"

    def matches(self, process: str, title: str) -> bool:
        """Whether this rule claims a window.

        Takes the two strings rather than an interval, so the same rules
        decide what a screenshot was as well as what a stretch of time was.
        They are the same question asked of the same two fields, and two
        matchers would eventually disagree.
        """
        subject = process if self.field == MatchField.PROCESS else title
        if not subject:
            return False
        return fnmatch(subject.casefold(), self.pattern.casefold())
