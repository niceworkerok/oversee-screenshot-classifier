"""A person's day as a sheet of frames.

One frame per capture, in time order, grouped by the hour it happened in.
That is the shape of the question a supervisor actually asks, which is never
"what is the total" first — it is "what was happening at eleven, and why is
there nothing at two".

It used to bucket the day into ten-minute slots and show the newest capture
in each, which quietly hid five of every six screenshots once the agent
started capturing every minute. A review surface that silently drops
evidence is worse than one that is hard to scroll.

Since 2026-12-11 each hour is a fixed grid of slots, one per capture interval,
and each moment sits in the slot its time falls in (`_slots_for`). Empty slots
are drawn too. A new screenshot then fills a place already waiting for it, and
nothing already on the page moves. Every moment still gets a slot.

Three decisions here are about honesty rather than layout.

A moment with no picture is still a frame, labelled with why — a privacy
rule, or a locked screen the agent cannot photograph. A hole in the sheet
would read as a broken agent when nothing of the kind happened
(`specs/constitution.md` P3).

What a frame says it is comes from the screen classifier: one word per
picture, the category it scored highest. It used to come from the rules that
categorise time, which read the window title. The owner decided on 2026-10-19
that the picture is the better evidence of the two; `spec.md` FR-K3 was
rewritten for it and `plan.md` §2.10 records what that gives up. The rules
still run and are still editable, but nothing on this page reads them.

Every number built from guesses is a count of pictures, or that count turned
into approximate minutes. The classifier labels single pictures taken every
few minutes; it does not measure elapsed time, and the page says so.

The hourly worked figure is the one thing here that is not a guess. It is
minutes the agent observed a foreground window, which is observation, and
nothing turns it into a grade.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.utils import timezone

from apps.activity.models import ActivityInterval, IntervalKind
from apps.captures.models import CaptureGroup, ClassificationStatus, ImageAsset, Screenshot
from apps.devices.models import Device

# How many capture moments the detail strip shows at once. The band and the
# totals still cover the whole window; only the thumbnails are paged, because a
# busy day holds thousands and loading them all at once is slow and, past about
# a thousand, more than SQLite will build a single query for.
PAGE_SIZE = 200

# Slots in one row of an hour's grid. Must match --cols in screenshots.html,
# because a row with nothing recorded in it is left out by these groups of four.
SLOTS_PER_ROW = 4


@dataclass(frozen=True)
class GuessKind:
    """One thing a picture can turn out to be, as a supervisor reads it.

    The classifier answers with its own six keys (`code`, `doc`, `chat`,
    `email`, `web`, `other`). Every word and colour a person sees comes from
    here instead, in one place, so the charts, the legend, the tag under a
    picture and the full-size viewer cannot drift apart.
    """

    key: str
    word: str
    colour: str


# In the order the charts stack them, which is the classifier's own order
# rather than largest-first, so the bands of two different hours can be
# compared by eye.
GUESS_KINDS: tuple[GuessKind, ...] = (
    GuessKind("code", "Coding", "#35e6ff"),
    GuessKind("doc", "Documents", "#ffb545"),
    GuessKind("chat", "Chat", "#4ade80"),
    GuessKind("email", "Email", "#8b7bff"),
    GuessKind("web", "Web", "#ff4fb2"),
    GuessKind("other", "Other", "#7a85b8"),
)

# A picture the pipeline has not answered for yet. Counted and shown rather
# than dropped or defaulted into a category: a slow classifier must not read
# as a quiet afternoon (FR-K3).
NOT_CLASSIFIED = GuessKind("", "Not classified yet", "#2f3860")

# A picture the classifier answered about and could not read.
UNREADABLE = GuessKind("failed", "Could not read", "#7c4a63")

# A `done` result naming a category this server does not know, which happens
# if the model's category list grows before this list does.
UNKNOWN_CATEGORY = GuessKind("unknown", "Unrecognised answer", "#555c85")

_BY_KEY = {kind.key: kind for kind in GUESS_KINDS}


def kind_of(status: str, top: str) -> GuessKind:
    """What one picture turned out to be, from its stored classification."""
    if status == ClassificationStatus.DONE:
        return _BY_KEY.get(top) or UNKNOWN_CATEGORY
    if status == ClassificationStatus.FAILED:
        return UNREADABLE
    return NOT_CLASSIFIED


def kind_for(asset: ImageAsset) -> GuessKind:
    """The same, for an image already loaded."""
    return kind_of(asset.classification_status, asset.classification_top)


@dataclass
class Frame:
    """One capture moment, with all of its displays shown together.

    One frame per moment, not per display: a two-monitor machine produces one
    frame holding both screens, shown side by side as a single wider thumbnail
    with one time and one label, rather than two separate frames. The displays
    share the moment's timestamp and category.
    """

    at: datetime
    # The CaptureGroup this frame draws, so its slot can be matched to it.
    group_id: object = None
    # The moment's displays, in display order. Empty when the moment was
    # recorded without a picture (a privacy rule, or a screen that could not be
    # photographed), in which case `suppressed` says why.
    shots: list[Screenshot] = field(default_factory=list)
    screens: int = 1
    suppressed: str = ""
    process: str = ""

    @property
    def label(self) -> str:
        return timezone.localtime(self.at).strftime("%H:%M")

    @property
    def has_image(self) -> bool:
        return bool(self.shots)

    @property
    def screen_guesses(self) -> list[ScreenGuess]:
        """Each screen with the one word it is, its colour and its scores.

        One per screen rather than one per moment: with two displays the
        classifier reads each picture separately, and they often disagree.
        """
        return [
            ScreenGuess(
                shot=shot,
                word=guess_label(shot.asset),
                colour=kind_for(shot.asset).colour,
                hover=guess_summary(shot.asset),
            )
            for shot in self.shots
        ]


@dataclass(frozen=True)
class ScreenGuess:
    """What the page shows under and over one picture.

    `word` is the headline answer, which is the top category alone — an image
    scored `code` 0.60 and `other` 0.30 reads as Coding (FR-K2, as amended
    2026-10-19). `hover` is the full set of scores, still labelled as a guess,
    because the top category alone cannot tell a confident answer from a close
    call and that is the only place the difference survives.
    """

    shot: Screenshot
    word: str
    colour: str
    hover: str


def guess_label(asset: ImageAsset) -> str:
    """The one word under a picture: its top category, or why there is none.

    The reader's word rather than the classifier's key, so a picture says
    "Coding" where the message said `code`, and the tag under a thumbnail
    matches the legend on the chart above it.
    """
    return kind_for(asset).word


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
class Slot:
    """One fixed place in an hour's grid, holding at most one capture moment.

    An hour has a slot per capture interval, so twelve at five minutes. Every
    slot is drawn, filled or not, which is what keeps the page still: a new
    screenshot fills the slot already waiting for it, and nothing else moves.
    """

    at: datetime
    frame: Frame | None = None
    # A moment belongs here, but it is on another page of thumbnails. Shown as
    # such rather than as empty, so a page boundary cannot pass for a gap.
    elsewhere: bool = False

    @property
    def label(self) -> str:
        return timezone.localtime(self.at).strftime("%H:%M")

    @property
    def recorded(self) -> bool:
        """Something happened in this slot: a picture, a moment with no picture
        (a locked screen, a rule), or a moment on another page."""
        return self.frame is not None or self.elsewhere


@dataclass
class Hour:
    """One row of the sheet."""

    starts_at: datetime
    frames: list[Frame] = field(default_factory=list)
    # Every moment in this hour over the whole window, not just this page, as
    # (group id, time). Slots are placed from these, so a screenshot sits in
    # the same place whichever page it is seen on.
    moments: list[tuple[object, datetime]] = field(default_factory=list)
    slots: list[Slot] = field(default_factory=list)
    active_seconds: float = 0.0
    observed_seconds: float = 0.0
    # Set over the whole window, not derived from the loaded frames, because a
    # held-back moment may be off the current page.
    held: bool = False
    # Pictures per guess for this hour, counted over the whole window for the
    # same reason: the band must describe the hour, not the page of thumbnails
    # that happens to be loaded. Keyed by GuessKind.key.
    guesses: Counter[str] = field(default_factory=Counter)

    @property
    def label(self) -> str:
        return timezone.localtime(self.starts_at).strftime("%H:%M")

    @property
    def worked(self) -> str:
        return format_span(self.active_seconds)

    @property
    def shown_slots(self) -> list[Slot]:
        """The slots the page draws: every row except those with nothing recorded.

        Rows are groups of SLOTS_PER_ROW from the hour's first slot, the same
        rows the page lays out. A row with even one recorded moment is kept
        whole, empty slots included, so each screenshot stays in its place.
        """
        shown: list[Slot] = []
        for start in range(0, len(self.slots), SLOTS_PER_ROW):
            row = self.slots[start : start + SLOTS_PER_ROW]
            if any(slot.recorded for slot in row):
                shown.extend(row)
        return shown

    @property
    def share_worked(self) -> float:
        return round(min(100.0, self.active_seconds * 100 / 3600), 2)

    @property
    def share_present(self) -> float:
        idle = max(0.0, self.observed_seconds - self.active_seconds)
        return round(min(100.0, idle * 100 / 3600), 2)

    @property
    def pictures(self) -> int:
        return sum(self.guesses.values())

    @property
    def mix(self) -> list[dict[str, object]]:
        """This hour's pictures split by guess, as shares of the hour's fill.

        Stacked in the fixed order of GUESS_KINDS so two hours can be compared
        by eye, with the two non-answers last because they are not activities.
        The shares are of this hour alone; how much of the hour was captured at
        all is the column's height, which is a separate fact.
        """
        counted = self.pictures
        if not counted:
            return []

        ordered = [*GUESS_KINDS, UNKNOWN_CATEGORY, UNREADABLE, NOT_CLASSIFIED]
        return [
            {
                "word": kind.word,
                "colour": kind.colour,
                "share": round(self.guesses[kind.key] * 100 / counted, 2),
                "pictures": self.guesses[kind.key],
            }
            for kind in ordered
            if self.guesses[kind.key]
        ]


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
    # How many screens wide every slot is drawn, the same for every slot on the
    # page: the machine's display count, or the widest moment if that is more.
    # A locked moment or an empty slot is then as wide as a two-screen picture,
    # so the rows of an hour, and the hours below it, line up.
    screens: int = 1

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
        Two separate facts in one column, deliberately. How tall the column
        stands is how much of that hour was captured at all, which is
        observation. What colours it is the mix of the classifier's guesses
        about those pictures. Unfilled height is time nothing was recorded,
        which is not the same as idle time and must not look like it.
        """
        return [
            {
                "label": hour.label,
                "height": round(min(100.0, hour.observed_seconds * 100 / 3600), 2),
                "mix": hour.mix,
                "pictures": hour.pictures,
                "held": hour.held,
                "worked": round(hour.active_seconds / 60),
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
                group_id=group.pk,
                shots=shots,
                screens=screens,
                suppressed=held,
                process=group.foreground_process,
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
    moments = 0
    for group_id, captured_at, suppressed in window.values_list("pk", "captured_at", "suppressed"):
        index = _hour_of(captured_at, since)
        hours[index].moments.append((group_id, captured_at))
        if suppressed:
            hours[index].held = True
        else:
            per_hour[index] += 1
            moments += 1
    for index, hour in enumerate(hours):
        hour.observed_seconds = min(3600.0, per_hour[index] * interval_seconds)
        hour.active_seconds = min(hour.active_seconds, hour.observed_seconds)
        if hour.frames:
            hour.slots = _slots_for(hour, interval_seconds)

    # What the window was, by the classifier, over every picture in it rather
    # than the page of thumbnails on screen. One pass fills both the per-hour
    # band and the day's split, so the two cannot disagree.
    day_counts: Counter[str] = Counter()
    for captured_at, status, top in Screenshot.objects.filter(
        device=device, captured_at__gte=since, captured_at__lt=until
    ).values_list("captured_at", "asset__classification_status", "asset__classification_top"):
        kind = kind_of(status or "", top or "")
        day_counts[kind.key] += 1
        hours[_hour_of(captured_at, since)].guesses[kind.key] += 1

    return Sheet(
        device=device,
        day=since,
        hours=hours,
        captures=Screenshot.objects.filter(
            device=device, captured_at__gte=since, captured_at__lt=until
        ).count(),
        suppressed=window.exclude(suppressed="").count(),
        totals=_guess_totals(day_counts, moments=moments, interval_seconds=interval_seconds),
        total=window.count(),
        shown=len(page),
        offset=offset,
        limit=limit,
        has_next=has_next,
        screens=max(
            1,
            len(device.display_topology or []),
            *(frame.screens for hour in hours for frame in hour.frames),
        ),
    )


def _guess_totals(
    counts: Counter[str], *, moments: int, interval_seconds: int
) -> list[dict[str, object]]:
    """The window split across the classifier's categories, largest first.

    Counted in pictures, because that is what the classifier answers about: a
    two-monitor moment is the two pictures it is, which is also how the detail
    strip shows it.

    The minutes beside each share are approximate and the page says so. They
    are the share of pictures applied to the time the machine was actually
    captured — moments seen multiplied by the capture interval — rather than
    pictures multiplied by the interval, which on a two-monitor machine would
    claim twice the day there was. Nothing here measures elapsed time: a screen
    that changed between two captures was never photographed
    (`plan.md` §2.10).
    """
    total = sum(counts.values())
    if not total:
        return []

    captured_minutes = moments * interval_seconds / 60
    ordered = sorted(
        [*GUESS_KINDS, UNKNOWN_CATEGORY, UNREADABLE, NOT_CLASSIFIED],
        key=lambda kind: -counts[kind.key],
    )
    return [
        {
            "name": kind.word,
            "colour": kind.colour,
            "frames": counts[kind.key],
            "share": round(counts[kind.key] * 100 / total, 1),
            "minutes": round(captured_minutes * counts[kind.key] / total),
        }
        for kind in ordered
        if counts[kind.key]
    ]


def _slots_for(hour: Hour, interval_seconds: int) -> list[Slot]:
    """Lay one hour out as fixed slots, each moment in the slot its time falls in.

    A capture at 09:17 on a five-minute interval belongs in the 09:15 slot.
    The agent varies its timing on purpose (`interval_jitter_pct`), so two
    moments can fall in one slot; the later one then moves to the next free
    slot, and an earlier one moves back if the hour runs out of room. Every
    moment keeps a slot and the slots stay in time order.

    The interval is the machine's current one. If it was faster when these
    were taken, an hour can hold more moments than slots, and the hour simply
    grows enough extra slots to hold them all rather than dropping any.
    """
    count = max(1, round(3600 / interval_seconds))
    moments = sorted(hour.moments, key=lambda moment: moment[1])
    size = max(count, len(moments))

    places: list[int] = []
    for _group_id, at in moments:
        wanted = int((at - hour.starts_at).total_seconds() // interval_seconds)
        wanted = max(0, min(count - 1, wanted))
        places.append(max(wanted, places[-1] + 1) if places else wanted)
    # Back from the end, so a crowded last slot pushes earlier moments back
    # rather than off the end of the hour.
    for index in range(len(places) - 1, -1, -1):
        ceiling = size - 1 if index == len(places) - 1 else places[index + 1] - 1
        places[index] = min(places[index], ceiling)

    loaded = {frame.group_id: frame for frame in hour.frames}
    slots = [
        Slot(at=hour.starts_at + timedelta(seconds=index * interval_seconds))
        for index in range(size)
    ]
    for (group_id, at), place in zip(moments, places, strict=True):
        frame = loaded.get(group_id)
        slots[place].frame = frame
        slots[place].elsewhere = frame is None
        # A slot past the hour's own count has no grid time of its own, so it
        # takes the time of the moment it holds.
        if place >= count:
            slots[place].at = at
    return slots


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
