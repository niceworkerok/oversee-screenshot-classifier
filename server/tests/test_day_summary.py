"""Describing a day with rules somebody wrote down.

One requirement carries this file and the rest follow from it: the answer has
to add up (`specs/spec.md` FR-T1). Every second of the window is in exactly
one row, and the rows sum to the elapsed time. A summary that quietly dropped
the awkward parts would be a more flattering number and a less true one, and
it is a statement about a real person's working day.

The second theme is that nothing here is a verdict. A category is applied only
where an administrator's rule matched, the rule travels with the time it
claimed, and idle, locked and paused time is never categorised at all.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta

import pytest
from django.utils import timezone

from apps.activity.defaults import seed_default_categories
from apps.activity.models import ActivityInterval, Category, CategoryRule, IntervalKind, MatchField
from apps.activity.summary import DaySummary, summarise_day
from apps.devices.models import Device, DeviceStatus
from apps.org.models import CapturePolicy, Organization
from apps.org.services import create_policy

pytestmark = pytest.mark.django_db

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

# A day that is over, so "now" never truncates the window mid-test.
YESTERDAY = timezone.localdate() - timedelta(days=1)


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme", slug="acme")


@pytest.fixture
def policy(organization: Organization) -> CapturePolicy:
    return create_policy(organization, disclosure_text=DISCLOSURE, activate=True)


@pytest.fixture
def device(organization: Organization, policy: CapturePolicy) -> Device:
    return Device.objects.create(
        organization=organization,
        policy=policy,
        hostname="WS-0001",
        machine_fingerprint="fp-0001",
        status=DeviceStatus.ACTIVE,
    )


def midnight(day: date | None = None) -> datetime:
    return timezone.make_aware(
        datetime.combine(day or YESTERDAY, time.min), timezone.get_current_timezone()
    )


def interval(
    device: Device,
    *,
    at: str,
    minutes: int,
    process: str = "",
    title: str = "",
    kind: str = IntervalKind.FOREGROUND,
    day: date | None = None,
) -> ActivityInterval:
    """One interval, placed by clock time on the day under test."""
    hour, minute = (int(part) for part in at.split(":"))
    start = midnight(day) + timedelta(hours=hour, minutes=minute)
    return ActivityInterval.objects.create(
        client_interval_id=uuid.uuid4(),
        device=device,
        kind=kind,
        started_at=start,
        ended_at=start + timedelta(minutes=minutes),
        foreground_process=process,
        foreground_title=title,
    )


def category(
    organization: Organization,
    name: str,
    *patterns: str,
    position: int = 10,
    field: str = MatchField.PROCESS,
) -> Category:
    made = Category.objects.create(organization=organization, name=name, position=position)
    for index, pattern in enumerate(patterns):
        CategoryRule.objects.create(
            category=made, field=field, pattern=pattern, position=(index + 1) * 10
        )
    return made


def summarise(device: Device, day: date | None = None) -> DaySummary:
    start = midnight(day)
    return summarise_day(device, since=start, until=start + timedelta(days=1))


def minutes_by_label(summary: DaySummary) -> dict[str, int]:
    return {row.label: row.minutes for row in summary.rows}


class TestTheDayAddsUp:
    """FR-T1, the requirement that reported durations sum to elapsed
    wall-clock time with no unattributed remainder."""

    def test_an_empty_day_is_entirely_no_data(self, device: Device) -> None:
        """Rather than an empty summary. "Nothing was reported" is a fact
        about the day, and twenty-four hours of it is still twenty-four
        hours."""
        summary = summarise(device)

        assert summary.adds_up()
        assert minutes_by_label(summary) == {"No data": 24 * 60}

    def test_a_worked_day_accounts_for_every_minute(
        self, device: Device, organization: Organization
    ) -> None:
        category(organization, "Development", "Code.exe")
        category(organization, "Browsing", "chrome.exe", position=50)

        interval(device, at="09:00", minutes=180, process="Code.exe")
        interval(device, at="12:00", minutes=60, kind=IntervalKind.IDLE)
        interval(device, at="13:00", minutes=120, process="chrome.exe")
        interval(device, at="15:00", minutes=60, process="solitaire.exe")

        summary = summarise(device)

        assert summary.adds_up()
        assert minutes_by_label(summary) == {
            "Development": 180,
            "Browsing": 120,
            "Uncategorised": 60,
            "Present but no input": 60,
            # Midnight to nine, and four in the afternoon to midnight.
            "No data": 9 * 60 + 8 * 60,
        }

    def test_an_interval_straddling_midnight_is_counted_once_on_each_side(
        self, device: Device, organization: Organization
    ) -> None:
        """Or the day would exceed itself, which is the arithmetic FR-T1
        exists to prevent."""
        category(organization, "Development", "Code.exe")
        interval(device, at="23:00", minutes=120, process="Code.exe")

        yesterday = summarise(device)
        today = summarise(device, day=timezone.localdate())

        assert yesterday.adds_up()
        assert minutes_by_label(yesterday)["Development"] == 60
        assert minutes_by_label(today)["Development"] == 60

    def test_today_is_measured_against_the_hours_that_have_happened(self, device: Device) -> None:
        """Not against twenty-four. A day in progress that read as mostly
        missing would be true and useless."""
        summary = summarise(device, day=timezone.localdate())

        assert summary.adds_up()
        assert summary.elapsed_seconds < 24 * 60 * 60


class TestWhatTheRulesDoAndDoNotDecide:
    def test_the_first_matching_rule_wins_and_is_named(
        self, device: Device, organization: Organization
    ) -> None:
        """First match, in the administrator's own order. Not "most specific",
        which needs a definition of specific that nobody writing a rule would
        guess."""
        category(organization, "Development", "Code.exe", position=10)
        category(organization, "Everything else", "*.exe", position=90)

        interval(device, at="09:00", minutes=60, process="Code.exe")

        summary = summarise(device)
        row = next(r for r in summary.rows if r.label == "Development")

        assert row.minutes == 60
        assert row.reason_lines() == [{"rule": "application matches Code.exe", "minutes": 60}]
        assert "Everything else" not in minutes_by_label(summary)

    def test_a_window_title_rule_can_split_one_application(
        self, device: Device, organization: Organization
    ) -> None:
        """Which is why there are two fields. Every tab of a browser is the
        same process, so a process-only rule would put documentation and a
        card game in the same bucket and be unarguable about it."""
        category(organization, "Games", "*solitaire*", position=10, field=MatchField.TITLE)
        category(organization, "Browsing", "chrome.exe", position=50)

        interval(device, at="09:00", minutes=30, process="chrome.exe", title="Django docs")
        interval(device, at="10:00", minutes=45, process="chrome.exe", title="Spider Solitaire")

        counted = minutes_by_label(summarise(device))

        assert counted["Games"] == 45
        assert counted["Browsing"] == 30

    def test_matching_ignores_case(self, device: Device, organization: Organization) -> None:
        """Window titles are not consistent about it, and a rule that silently
        missed half a day would be worse than no rule."""
        category(organization, "Documents", "winword.exe")
        interval(device, at="09:00", minutes=60, process="WINWORD.EXE")

        assert minutes_by_label(summarise(device))["Documents"] == 60

    def test_idle_locked_and_paused_are_never_categorised(
        self, device: Device, organization: Organization
    ) -> None:
        """ "Not at the keyboard" is an observation. Putting it in a bucket
        with a name would make it a verdict, and a rule matching everything
        must not be able to swallow it."""
        category(organization, "Everything", "*")

        interval(device, at="09:00", minutes=30, kind=IntervalKind.IDLE)
        interval(device, at="10:00", minutes=30, kind=IntervalKind.LOCKED)
        interval(device, at="11:00", minutes=30, kind=IntervalKind.PAUSED)

        counted = minutes_by_label(summarise(device))

        assert "Everything" not in counted
        assert counted["Present but no input"] == 30
        assert counted["Session locked"] == 30
        assert counted["Monitoring paused by the user"] == 30

    def test_unseen_foreground_is_not_the_same_as_a_gap(
        self, device: Device, organization: Organization
    ) -> None:
        """ "We were there and could not look" and "we were not there" are
        different facts, and the agent reports them as different kinds."""
        interval(device, at="09:00", minutes=30, kind=IntervalKind.UNKNOWN)

        counted = minutes_by_label(summarise(device))

        assert counted["Foreground could not be observed"] == 30
        assert counted["No data"] == 24 * 60 - 30

    def test_time_no_rule_claimed_stays_uncategorised(
        self, device: Device, organization: Organization
    ) -> None:
        """Never folded into the smallest category, or into "other work"."""
        category(organization, "Development", "Code.exe")
        interval(device, at="09:00", minutes=90, process="mystery.exe")

        assert minutes_by_label(summarise(device))["Uncategorised"] == 90

    def test_an_organizations_rules_do_not_describe_another_one(
        self, device: Device, organization: Organization
    ) -> None:
        """A rule leaking across would be a wrong statement about somebody,
        not just a wrong colour."""
        theirs = Organization.objects.create(name="Other", slug="other")
        category(theirs, "Development", "Code.exe")

        interval(device, at="09:00", minutes=60, process="Code.exe")

        counted = minutes_by_label(summarise(device))
        assert "Development" not in counted
        assert counted["Uncategorised"] == 60


class TestChangingARuleChangesTheSummary:
    """The acceptance criterion for this step, and the reason the rules are
    editable at all: the observations stay, and what we say about them is
    arguable."""

    def test_adding_a_rule_moves_the_time_and_says_which_rule_did_it(
        self, device: Device, organization: Organization
    ) -> None:
        interval(device, at="09:00", minutes=120, process="figma.exe")

        before = minutes_by_label(summarise(device))
        assert before["Uncategorised"] == 120

        category(organization, "Design", "figma.exe")

        after = summarise(device)
        row = next(r for r in after.rows if r.label == "Design")
        assert row.minutes == 120
        assert row.reason_lines() == [{"rule": "application matches figma.exe", "minutes": 120}]
        assert "Uncategorised" not in minutes_by_label(after)
        assert after.adds_up()

    def test_the_underlying_interval_is_untouched(
        self, device: Device, organization: Organization
    ) -> None:
        """Changing the rules re-describes a day. It never rewrites it."""
        made = interval(device, at="09:00", minutes=120, process="figma.exe")
        category(organization, "Design", "figma.exe")

        summarise(device)
        made.refresh_from_db()

        assert made.foreground_process == "figma.exe"
        assert made.duration == timedelta(minutes=120)


class TestTheTimelineStrip:
    def test_the_segments_cover_the_clock_face_not_just_the_worked_part(
        self, device: Device, organization: Organization
    ) -> None:
        category(organization, "Development", "Code.exe")
        interval(device, at="09:00", minutes=60, process="Code.exe")

        summary = summarise(device)

        assert summary.segments[0].left == 0.0
        last = summary.segments[-1]
        assert round(last.left + last.width) == 100

    def test_a_gap_is_drawn_rather_than_skipped(
        self, device: Device, organization: Organization
    ) -> None:
        """A strip with a hole in it and a strip with nothing in that hour
        look identical. One is a fact and the other is a rendering bug."""
        category(organization, "Development", "Code.exe")
        interval(device, at="09:00", minutes=60, process="Code.exe")
        interval(device, at="11:00", minutes=60, process="Code.exe")

        labels = [segment.label for segment in summarise(device).segments]

        assert labels == ["No data", "Development", "No data", "Development", "No data"]


class TestTheStartingCategories:
    def test_they_are_written_once_and_never_restored(self, organization: Organization) -> None:
        """Running setup again must not undo somebody's edits. The whole point
        of the feature is that these belong to the administrator."""
        assert seed_default_categories(organization) == 5

        Category.objects.filter(organization=organization, name="Browsing").delete()

        assert seed_default_categories(organization) == 0
        assert not Category.objects.filter(organization=organization, name="Browsing").exists()

    def test_they_actually_categorise_a_normal_morning(
        self, device: Device, organization: Organization
    ) -> None:
        """A starting set that left everything uncategorised would teach
        nobody what a rule is for."""
        seed_default_categories(organization)

        interval(device, at="09:00", minutes=60, process="Code.exe")
        interval(device, at="10:00", minutes=30, process="Teams.exe")
        interval(device, at="11:00", minutes=30, process="chrome.exe")

        counted = minutes_by_label(summarise(device))

        assert counted["Development"] == 60
        assert counted["Communication"] == 30
        assert counted["Browsing"] == 30
