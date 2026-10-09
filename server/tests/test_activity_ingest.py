"""Reporting what a workstation was doing.

Two things are being protected here. One is idempotency: an agent that resends
a batch whose response it never saw must not double somebody's day. The other
is that the durations have to add up — no overlaps, and gaps reported as gaps
rather than folded into idle (specs/spec.md FR-T1, FR-T3).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.activity.models import (
    MAX_INTERVAL_DURATION,
    MAX_INTERVALS_PER_BATCH,
    ActivityInterval,
    IntervalKind,
)
from apps.activity.services import (
    IntervalRejection,
    ingest_intervals,
    observed_duration,
    unobserved_duration,
)
from apps.common.errors import ErrorCode
from apps.devices.auth import issue_device_tokens
from apps.devices.models import Device, DeviceStatus
from apps.devices.services import record_consent
from apps.org.models import CapturePolicy, Organization
from apps.org.services import create_policy

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

pytestmark = pytest.mark.django_db


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme Logistics", slug="acme")


@pytest.fixture
def policy(organization: Organization) -> CapturePolicy:
    return create_policy(organization, disclosure_text=DISCLOSURE, activate=True)


def make_device(
    organization: Organization,
    policy: CapturePolicy,
    *,
    consented: bool = True,
    fingerprint: str = "fp-0001",
    hostname: str = "WS-0001",
) -> Device:
    device = Device.objects.create(
        organization=organization,
        policy=policy,
        hostname=hostname,
        machine_fingerprint=fingerprint,
        status=DeviceStatus.PENDING_CONSENT,
    )
    if consented:
        record_consent(
            device,
            disclosure_sha256=policy.disclosure_sha256,
            acknowledged_at=timezone.now(),
        )
        device.refresh_from_db()
    return device


@pytest.fixture
def device(organization: Organization, policy: CapturePolicy) -> Device:
    return make_device(organization, policy)


def agent_for(device: Device) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_device_tokens(device).access_token}")
    return client


@pytest.fixture
def agent(device: Device) -> APIClient:
    return agent_for(device)


DAY_START = datetime(2026, 10, 8, 9, 0, tzinfo=UTC)


def interval(
    minutes_in: int = 0,
    minutes_long: int = 20,
    *,
    kind: str = IntervalKind.FOREGROUND,
    process: str = "Code.exe",
    title: str = "services.py - oversee",
    client_interval_id: Any = None,
    base: datetime = DAY_START,
) -> dict[str, Any]:
    """One interval, described in minutes from a fixed start.

    Fixed rather than relative to now, so a test reading "20 minutes in the
    editor, then 5 in a browser" says exactly that.
    """
    started = base + timedelta(minutes=minutes_in)
    body: dict[str, Any] = {
        "client_interval_id": str(client_interval_id or uuid.uuid4()),
        "kind": kind,
        "started_at": started.isoformat(),
        "ended_at": (started + timedelta(minutes=minutes_long)).isoformat(),
        "device_timezone": "Europe/London",
        "foreground_process": process if kind == IntervalKind.FOREGROUND else "",
        "foreground_title": title if kind == IntervalKind.FOREGROUND else "",
    }
    return body


def send(client: APIClient, *intervals: dict[str, Any]) -> Any:
    return client.post(reverse("activity:events"), {"intervals": list(intervals)}, format="json")


class TestStoringIntervals:
    def test_a_batch_is_stored(self, agent: APIClient) -> None:
        response = send(agent, interval(0, 20), interval(20, 5, process="firefox.exe"))

        assert response.status_code == 200, response.content
        assert response.json()["stored"] == 2
        assert ActivityInterval.objects.count() == 2

    def test_the_durations_are_what_was_reported(self, agent: APIClient) -> None:
        """FR-T1: twenty minutes in an editor then five in a browser produces
        two intervals with those durations."""
        send(agent, interval(0, 20), interval(20, 5, process="firefox.exe"))

        rows = {row.foreground_process: row for row in ActivityInterval.objects.all()}
        assert rows["Code.exe"].duration == timedelta(minutes=20)
        assert rows["firefox.exe"].duration == timedelta(minutes=5)

    def test_the_intervals_belong_to_the_authenticated_device(
        self, agent: APIClient, device: Device
    ) -> None:
        send(agent, interval())

        assert ActivityInterval.objects.get().device == device

    def test_the_foreground_context_is_kept(self, agent: APIClient) -> None:
        """This is what the categorisation rules later match on."""
        send(agent, interval())

        row = ActivityInterval.objects.get()
        assert row.foreground_process == "Code.exe"
        assert row.foreground_title == "services.py - oversee"

    def test_the_result_names_every_interval(self, agent: APIClient) -> None:
        first = str(uuid.uuid4())
        second = str(uuid.uuid4())

        response = send(
            agent,
            interval(0, 20, client_interval_id=first),
            interval(20, 5, client_interval_id=second, process="firefox.exe"),
        )

        reported = {r["client_interval_id"] for r in response.json()["results"]}
        assert reported == {first, second}

    def test_a_received_time_is_recorded_separately(self, agent: APIClient) -> None:
        """So a wrong workstation clock is visible rather than silently
        believed."""
        send(agent, interval())

        row = ActivityInterval.objects.get()
        assert row.received_at > row.started_at

    def test_non_working_kinds_need_no_process(self, agent: APIClient) -> None:
        response = send(
            agent,
            interval(0, 10, kind=IntervalKind.IDLE),
            interval(10, 5, kind=IntervalKind.LOCKED),
            interval(15, 5, kind=IntervalKind.PAUSED),
            interval(20, 5, kind=IntervalKind.UNKNOWN),
        )

        assert response.json()["stored"] == 4

    def test_a_full_batch_is_accepted(self, agent: APIClient) -> None:
        batch = [interval(minute, 1) for minute in range(MAX_INTERVALS_PER_BATCH)]

        response = send(agent, *batch)

        assert response.status_code == 200
        assert response.json()["stored"] == MAX_INTERVALS_PER_BATCH


class TestReplay:
    def test_the_same_batch_twice_adds_nothing(self, agent: APIClient) -> None:
        """What a retrying agent produces. Doubling it would double somebody's
        reported day."""
        batch = [interval(0, 20), interval(20, 5, process="firefox.exe")]

        first = send(agent, *batch)
        second = send(agent, *batch)

        assert first.json()["stored"] == 2
        assert second.json()["stored"] == 0
        assert second.json()["duplicates"] == 2
        assert ActivityInterval.objects.count() == 2

    def test_a_partly_replayed_batch_stores_only_the_new(self, agent: APIClient) -> None:
        already = interval(0, 20)
        send(agent, already)

        response = send(agent, already, interval(20, 5, process="firefox.exe"))

        body = response.json()
        assert body["stored"] == 1
        assert body["duplicates"] == 1
        assert body["rejected"] == 0
        assert ActivityInterval.objects.count() == 2

    def test_a_repeated_identifier_within_one_batch(self, agent: APIClient) -> None:
        repeated = str(uuid.uuid4())

        response = send(
            agent,
            interval(0, 20, client_interval_id=repeated),
            interval(0, 20, client_interval_id=repeated),
        )

        assert response.json()["stored"] == 1
        assert response.json()["duplicates"] == 1
        assert ActivityInterval.objects.count() == 1

    def test_the_same_identifier_with_different_times_is_refused(self, agent: APIClient) -> None:
        """Not a replay. Keeping either version silently would make the day's
        total depend on which request arrived first."""
        client_id = str(uuid.uuid4())
        send(agent, interval(0, 20, client_interval_id=client_id))

        response = send(agent, interval(0, 45, client_interval_id=client_id))

        assert response.json()["rejected"] == 1
        assert response.json()["results"][0]["code"] == IntervalRejection.CONFLICTS_WITH_STORED
        assert ActivityInterval.objects.get().duration == timedelta(minutes=20)

    def test_two_devices_may_use_the_same_identifier(
        self, agent: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Identifiers are unique per device. A coincidence between two agents
        must not let one device's choice refuse another's data."""
        shared = str(uuid.uuid4())
        other = make_device(organization, policy, fingerprint="fp-0002", hostname="WS-0002")

        send(agent, interval(0, 20, client_interval_id=shared))
        response = send(agent_for(other), interval(0, 20, client_interval_id=shared))

        assert response.json()["stored"] == 1
        assert ActivityInterval.objects.count() == 2


class TestOverlaps:
    def test_an_interval_overlapping_a_stored_one_is_refused(self, agent: APIClient) -> None:
        """Two intervals covering the same second would double-count it, and a
        day's durations have to sum to elapsed time (FR-T1)."""
        send(agent, interval(0, 20))

        response = send(agent, interval(10, 20, process="firefox.exe"))

        assert response.json()["rejected"] == 1
        assert response.json()["results"][0]["code"] == IntervalRejection.OVERLAPS_ANOTHER
        assert ActivityInterval.objects.count() == 1

    def test_an_overlap_inside_one_batch_is_refused(self, agent: APIClient) -> None:
        """Only checking the database would let a single request store its own
        overlapping pair."""
        response = send(agent, interval(0, 20), interval(10, 20, process="firefox.exe"))

        assert response.json()["stored"] == 1
        assert response.json()["rejected"] == 1
        assert ActivityInterval.objects.count() == 1

    def test_touching_intervals_are_not_an_overlap(self, agent: APIClient) -> None:
        """One ending exactly where the next begins is a handover, not a shared
        second. Refusing it would refuse every normal sequence."""
        response = send(agent, interval(0, 20), interval(20, 5, process="firefox.exe"))

        assert response.json()["stored"] == 2

    def test_an_interval_enclosing_a_stored_one_is_refused(self, agent: APIClient) -> None:
        send(agent, interval(10, 5))

        response = send(agent, interval(0, 60, process="firefox.exe"))

        assert response.json()["rejected"] == 1

    def test_an_overlap_on_another_device_is_not_an_overlap(
        self, agent: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        other = make_device(organization, policy, fingerprint="fp-0002", hostname="WS-0002")
        send(agent, interval(0, 20))

        response = send(agent_for(other), interval(0, 20))

        assert response.json()["stored"] == 1


class TestRefusals:
    def test_an_interval_ending_before_it_starts(self, agent: APIClient) -> None:
        backwards = interval(20, 20)
        backwards["ended_at"] = (DAY_START + timedelta(minutes=5)).isoformat()

        response = send(agent, backwards)

        assert response.json()["rejected"] == 1
        assert response.json()["results"][0]["code"] == IntervalRejection.ENDS_BEFORE_IT_STARTS
        assert ActivityInterval.objects.count() == 0

    def test_an_interval_of_no_length(self, agent: APIClient) -> None:
        response = send(agent, interval(0, 0))

        assert response.json()["rejected"] == 1
        assert response.json()["results"][0]["code"] == IntervalRejection.ENDS_BEFORE_IT_STARTS

    def test_an_interval_longer_than_a_day(self, agent: APIClient) -> None:
        """A day is the point past which the agent has clearly stopped closing
        intervals at all."""
        too_long = interval(0, 1)
        past_the_cap = DAY_START + MAX_INTERVAL_DURATION + timedelta(minutes=1)
        too_long["ended_at"] = past_the_cap.isoformat()

        response = send(agent, too_long)

        assert response.json()["rejected"] == 1
        assert response.json()["results"][0]["code"] == IntervalRejection.TOO_LONG

    def test_an_interval_dated_tomorrow(self, agent: APIClient) -> None:
        response = send(agent, interval(0, 20, base=timezone.now() + timedelta(days=2)))

        assert response.json()["rejected"] == 1
        assert response.json()["results"][0]["code"] == IntervalRejection.FROM_THE_FUTURE

    def test_one_bad_interval_does_not_block_the_rest(self, agent: APIClient) -> None:
        """An agent sending a backlog must not lose four hundred and ninety-nine
        good intervals to one bad one."""
        broken = interval(100, 20)
        broken["ended_at"] = DAY_START.isoformat()

        response = send(agent, interval(0, 20), broken, interval(20, 5, process="firefox.exe"))

        assert response.json()["stored"] == 2
        assert response.json()["rejected"] == 1

    def test_a_foreground_interval_must_name_its_application(self, agent: APIClient) -> None:
        """Otherwise the row says only that someone was working, which would
        surface as Uncategorised for the agent's fault rather than a missing
        rule."""
        nameless = interval(0, 20)
        nameless["foreground_process"] = ""

        response = send(agent, nameless)

        assert response.status_code == 400
        assert ActivityInterval.objects.count() == 0

    def test_an_unknown_kind(self, agent: APIClient) -> None:
        response = send(agent, interval(0, 20, kind="gaming"))

        assert response.status_code == 400

    def test_an_empty_batch(self, agent: APIClient) -> None:
        response = send(agent)

        assert response.status_code == 400

    def test_a_batch_over_the_limit(self, agent: APIClient) -> None:
        batch = [interval(minute, 1) for minute in range(MAX_INTERVALS_PER_BATCH + 1)]

        response = send(agent, *batch)

        assert response.status_code == 400
        assert ActivityInterval.objects.count() == 0

    def test_a_malformed_interval(self, agent: APIClient) -> None:
        response = send(agent, {"client_interval_id": "not-a-uuid"})

        assert response.status_code == 400

    def test_an_unconsented_device_is_refused(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """What a person had open is information about them even without a
        picture of it."""
        unconsented = make_device(
            organization, policy, consented=False, fingerprint="fp-0002", hostname="WS-0002"
        )

        response = send(agent_for(unconsented), interval())

        assert response.status_code == 451
        assert response.json()["code"] == ErrorCode.CONSENT_REQUIRED.value
        assert ActivityInterval.objects.count() == 0

    def test_a_revoked_device_is_refused(self, device: Device) -> None:
        device.status = DeviceStatus.REVOKED
        device.revoked_at = timezone.now()
        device.save()

        response = send(agent_for(device), interval())

        assert response.status_code == 403
        assert response.json()["code"] == ErrorCode.DEVICE_REVOKED.value

    def test_an_unauthenticated_batch_is_refused(self) -> None:
        response = send(APIClient(), interval())

        assert response.status_code == 401
        assert ActivityInterval.objects.count() == 0

    def test_no_device_field_is_accepted(self) -> None:
        from apps.activity.serializers import ActivityIntervalSerializer

        fields = set(ActivityIntervalSerializer().fields)

        assert "device" not in fields
        assert "device_id" not in fields


class TestSummingADay:
    """FR-T1 and FR-T3: the totals have to be honest about what is known."""

    def test_observed_time_is_the_sum_of_the_intervals(
        self, agent: APIClient, device: Device
    ) -> None:
        send(agent, interval(0, 20), interval(20, 5, process="firefox.exe"))

        total = observed_duration(device, since=DAY_START, until=DAY_START + timedelta(hours=1))

        assert total == timedelta(minutes=25)

    def test_observed_time_can_be_narrowed_to_one_kind(
        self, agent: APIClient, device: Device
    ) -> None:
        send(agent, interval(0, 20), interval(20, 10, kind=IntervalKind.IDLE))

        working = observed_duration(
            device,
            since=DAY_START,
            until=DAY_START + timedelta(hours=1),
            kind=IntervalKind.FOREGROUND,
        )

        assert working == timedelta(minutes=20)

    def test_an_interval_straddling_the_window_is_clipped(
        self, agent: APIClient, device: Device
    ) -> None:
        """Without clipping, a day's total could exceed the day."""
        send(agent, interval(0, 60))

        total = observed_duration(device, since=DAY_START, until=DAY_START + timedelta(minutes=10))

        assert total == timedelta(minutes=10)

    def test_time_no_interval_covers_is_a_gap(self, agent: APIClient, device: Device) -> None:
        """A gap means the agent was not running. It is not idle, and folding
        the two together would hide which happened (FR-T3)."""
        send(agent, interval(0, 20), interval(40, 20, process="firefox.exe"))

        gap = unobserved_duration(device, since=DAY_START, until=DAY_START + timedelta(hours=1))

        assert gap == timedelta(minutes=20)

    def test_a_fully_covered_window_has_no_gap(self, agent: APIClient, device: Device) -> None:
        send(agent, interval(0, 30), interval(30, 30, kind=IntervalKind.IDLE))

        gap = unobserved_duration(device, since=DAY_START, until=DAY_START + timedelta(hours=1))

        assert gap == timedelta()

    def test_idle_is_not_counted_as_working_time(self, agent: APIClient) -> None:
        send(agent, interval(0, 20), interval(20, 10, kind=IntervalKind.IDLE))

        working = [row for row in ActivityInterval.objects.all() if row.is_working_time]

        assert len(working) == 1
        assert working[0].kind == IntervalKind.FOREGROUND


class TestTheServiceDirectly:
    def test_ingesting_an_empty_list_is_harmless(self, device: Device) -> None:
        batch = ingest_intervals(device, [])

        assert batch.stored == 0
        assert batch.results == []

    def test_the_database_refuses_a_backwards_interval(self, device: Device) -> None:
        """The service checks this, and so does the table. Defence in depth for
        a row that would otherwise make a duration negative."""
        from django.db.utils import IntegrityError

        with pytest.raises(IntegrityError):
            ActivityInterval.objects.create(
                device=device,
                client_interval_id=uuid.uuid4(),
                kind=IntervalKind.IDLE,
                started_at=DAY_START,
                ended_at=DAY_START - timedelta(minutes=1),
            )
