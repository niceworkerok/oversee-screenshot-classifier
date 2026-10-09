"""An agent checking in.

A heartbeat does two jobs, and both are tested here. It tells a supervisor that
a machine is alive and what state it is in — so a quiet device can be told from
a broken one and from a person who simply did no work — and it is where the
server hands the agent its pending instructions.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.captures.models import CaptureGap
from apps.captures.services import MAX_GAPS_PER_HEARTBEAT
from apps.common.errors import ErrorCode
from apps.devices.auth import issue_device_tokens
from apps.devices.models import (
    MISSED_HEARTBEATS_BEFORE_OFFLINE,
    SUSPICIOUS_CLOCK_OFFSET_MS,
    Device,
    DeviceStatus,
    Heartbeat,
)
from apps.devices.services import AgentCommand, record_consent, record_heartbeat
from apps.org.models import CapturePolicy, Organization
from apps.org.services import clone_to_new_version, create_policy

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


def beat(client: APIClient, **overrides: Any) -> Any:
    body: dict[str, Any] = {
        "reported_at": timezone.now().isoformat(),
        "agent_version": "0.1.0",
        "policy_version_applied": 1,
        "spool_depth": 0,
        "spool_bytes": 0,
    }
    body.update(overrides)
    return client.post(reverse("agent:heartbeat"), body, format="json")


class TestCheckingIn:
    def test_a_heartbeat_is_recorded(self, agent: APIClient) -> None:
        response = beat(agent)

        assert response.status_code == 200, response.content
        assert Heartbeat.objects.count() == 1

    def test_the_response_tells_the_agent_when_to_return(
        self, agent: APIClient, policy: CapturePolicy
    ) -> None:
        response = beat(agent)

        assert response.json()["next_heartbeat_seconds"] == policy.heartbeat_interval_seconds

    def test_the_device_row_carries_the_latest_state(
        self, agent: APIClient, device: Device
    ) -> None:
        """So a roster can be rendered without reading the whole history."""
        beat(agent, spool_depth=12)

        device.refresh_from_db()
        assert device.last_heartbeat_at is not None
        assert device.spool_depth == 12
        assert device.agent_version == "0.1.0"

    def test_the_history_is_kept(self, agent: APIClient) -> None:
        """A row per beat, so a supervisor can see how a device got into the
        state it is in rather than only what that state is."""
        beat(agent, spool_depth=1)
        beat(agent, spool_depth=5)
        beat(agent, spool_depth=20)

        depths = list(
            Heartbeat.objects.order_by("received_at").values_list("spool_depth", flat=True)
        )
        assert depths == [1, 5, 20]

    def test_a_rising_spool_is_visible(self, agent: APIClient, device: Device) -> None:
        """What a device whose uploads are failing looks like."""
        beat(agent, spool_depth=200, spool_bytes=50_000_000)

        device.refresh_from_db()
        assert device.spool_depth == 200
        assert Heartbeat.objects.get().spool_bytes == 50_000_000

    def test_the_beat_belongs_to_the_authenticated_device(
        self, agent: APIClient, device: Device
    ) -> None:
        beat(agent)

        assert Heartbeat.objects.get().device == device

    def test_a_device_becomes_online(self, agent: APIClient, device: Device) -> None:
        assert device.is_online is False

        beat(agent)

        device.refresh_from_db()
        assert device.is_online is True

    def test_a_silent_device_reads_offline(self, device: Device, agent: APIClient) -> None:
        """Offline is an operational state. It must never be read as "this
        person did no work"."""
        beat(agent)
        device.refresh_from_db()
        missed = device.policy.heartbeat_interval_seconds * MISSED_HEARTBEATS_BEFORE_OFFLINE

        Device.objects.filter(pk=device.pk).update(
            last_heartbeat_at=timezone.now() - timedelta(seconds=missed + 60)
        )

        device.refresh_from_db()
        assert device.is_online is False

    def test_a_device_that_never_reported_is_not_online(self, device: Device) -> None:
        assert device.last_heartbeat_at is None
        assert device.is_online is False


class TestTheClock:
    def test_the_offset_is_measured_by_the_server(self, agent: APIClient) -> None:
        """Measured here rather than accepted from the agent: a clock that is
        wrong cannot be trusted to say how wrong it is."""
        ahead = timezone.now() + timedelta(minutes=10)

        response = beat(agent, reported_at=ahead.isoformat())

        offset = response.json()["clock_offset_ms"]
        assert offset > 9 * 60 * 1000
        assert Heartbeat.objects.get().clock_offset_ms == offset

    def test_a_clock_behind_the_server_is_negative(self, agent: APIClient) -> None:
        behind = timezone.now() - timedelta(minutes=10)

        response = beat(agent, reported_at=behind.isoformat())

        assert response.json()["clock_offset_ms"] < -9 * 60 * 1000

    def test_a_matching_clock_is_near_zero(self, agent: APIClient) -> None:
        response = beat(agent)

        assert abs(response.json()["clock_offset_ms"]) < 5_000

    def test_a_skewed_clock_is_flagged_on_the_row(self, agent: APIClient) -> None:
        beat(agent, reported_at=(timezone.now() + timedelta(hours=1)).isoformat())

        assert Heartbeat.objects.get().has_suspicious_clock is True

    def test_a_good_clock_is_not_flagged(self, agent: APIClient) -> None:
        beat(agent)

        assert Heartbeat.objects.get().has_suspicious_clock is False

    def test_there_is_no_self_reported_offset_field(self) -> None:
        from apps.devices.serializers import HeartbeatSerializer

        assert "clock_offset_ms" not in set(HeartbeatSerializer().fields)


class TestCommands:
    def test_a_healthy_agent_is_told_nothing(self, agent: APIClient) -> None:
        response = beat(agent)

        assert response.json()["commands"] == []

    def test_a_stale_policy_is_reported(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        clone_to_new_version(policy, capture_interval_seconds=30, activate=True)

        response = beat(agent, policy_version_applied=1)

        assert AgentCommand.POLICY_CHANGED in response.json()["commands"]

    def test_an_agent_that_has_applied_nothing_is_told_to_fetch(
        self, agent: APIClient, device: Device
    ) -> None:
        """A freshly enrolled device has not polled yet."""
        assert device.policy_version_applied is None

        response = beat(agent, policy_version_applied=None)

        assert AgentCommand.POLICY_CHANGED in response.json()["commands"]

    def test_applying_the_current_policy_clears_the_command(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        """The device row is reread before the commands are decided, so an agent
        is not told a policy is unapplied in the same breath it reported
        applying it."""
        newer = clone_to_new_version(policy, capture_interval_seconds=30, activate=True)
        device.policy = newer
        device.save(update_fields=["policy"])

        response = beat(agent, policy_version_applied=newer.version)

        assert AgentCommand.POLICY_CHANGED not in response.json()["commands"]

    def test_an_unconsented_device_is_told_to_show_the_notice(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Its captures are being refused, so this is the instruction that
        matters most."""
        unconsented = make_device(
            organization, policy, consented=False, fingerprint="fp-0002", hostname="WS-0002"
        )

        response = beat(agent_for(unconsented))

        assert response.json()["commands"][0] == AgentCommand.CONSENT_REQUIRED

    def test_changed_wording_requires_consent_again(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        """Keyed on the disclosure digest: if what people are told changes, the
        acknowledgement has to be collected again."""
        reworded = clone_to_new_version(
            policy, disclosure_text=DISCLOSURE + " Recordings are kept for 60 days.", activate=True
        )
        device.policy = reworded
        device.save(update_fields=["policy"])

        response = beat(agent, policy_version_applied=reworded.version)

        assert AgentCommand.CONSENT_REQUIRED in response.json()["commands"]

    def test_a_skewed_clock_is_reported(self, agent: APIClient) -> None:
        ahead = timezone.now() + timedelta(milliseconds=SUSPICIOUS_CLOCK_OFFSET_MS + 60_000)

        response = beat(agent, reported_at=ahead.isoformat())

        assert AgentCommand.CLOCK_SKEWED in response.json()["commands"]

    def test_consent_comes_before_the_other_instructions(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        unconsented = make_device(
            organization, policy, consented=False, fingerprint="fp-0002", hostname="WS-0002"
        )
        ahead = timezone.now() + timedelta(hours=2)

        response = beat(
            agent_for(unconsented), policy_version_applied=None, reported_at=ahead.isoformat()
        )

        commands = response.json()["commands"]
        assert commands[0] == AgentCommand.CONSENT_REQUIRED
        assert set(commands) == {
            AgentCommand.CONSENT_REQUIRED,
            AgentCommand.POLICY_CHANGED,
            AgentCommand.CLOCK_SKEWED,
        }

    def test_there_is_no_revoked_command(self) -> None:
        """A withdrawn device cannot reach this endpoint, so a command saying so
        would be unreachable code pretending to be a safeguard. The 403 carrying
        device_revoked is the instruction."""
        assert not hasattr(AgentCommand, "REVOKED")


class TestAPausedAgent:
    def test_a_claimed_pause_is_recorded(self, agent: APIClient) -> None:
        until = timezone.now() + timedelta(minutes=15)

        beat(agent, paused_until=until.isoformat())

        assert Heartbeat.objects.get().paused_until_reported is not None

    def test_a_claimed_pause_does_not_reach_the_device(
        self, agent: APIClient, device: Device
    ) -> None:
        """A self-declared pause is a claim, not an authorisation. Nothing
        authoritative may read it as a grant."""
        beat(agent, paused_until=(timezone.now() + timedelta(hours=8)).isoformat())

        device.refresh_from_db()
        assert not hasattr(device, "paused_until")
        assert device.may_capture is True


class TestRefusals:
    def test_a_device_awaiting_consent_may_still_check_in(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Refusing it would make a machine waiting for its user look identical
        to one that was switched off."""
        unconsented = make_device(
            organization, policy, consented=False, fingerprint="fp-0002", hostname="WS-0002"
        )

        response = beat(agent_for(unconsented))

        assert response.status_code == 200
        assert Heartbeat.objects.count() == 1

    def test_a_revoked_device_is_refused(self, device: Device) -> None:
        device.status = DeviceStatus.REVOKED
        device.revoked_at = timezone.now()
        device.save()

        response = beat(agent_for(device))

        assert response.status_code == 403
        assert response.json()["code"] == ErrorCode.DEVICE_REVOKED.value
        assert Heartbeat.objects.count() == 0

    def test_a_decommissioned_device_is_refused(self, device: Device) -> None:
        device.status = DeviceStatus.DECOMMISSIONED
        device.decommissioned_at = timezone.now()
        device.save()

        response = beat(agent_for(device))

        assert response.status_code == 403

    def test_an_unauthenticated_beat_is_refused(self) -> None:
        response = beat(APIClient())

        assert response.status_code == 401
        assert Heartbeat.objects.count() == 0

    def test_a_beat_with_no_reported_time(self, agent: APIClient) -> None:
        response = agent.post(reverse("agent:heartbeat"), {"spool_depth": 0}, format="json")

        assert response.status_code == 400
        assert Heartbeat.objects.count() == 0

    @pytest.mark.parametrize(
        "bad",
        [
            {"reported_at": "not-a-time"},
            {"spool_depth": -1},
            {"spool_bytes": -1},
            {"policy_version_applied": 0},
        ],
    )
    def test_a_malformed_beat_is_refused(self, agent: APIClient, bad: dict[str, Any]) -> None:
        response = beat(agent, **bad)

        assert response.status_code == 400
        assert Heartbeat.objects.count() == 0

    def test_no_device_field_is_accepted(self) -> None:
        from apps.devices.serializers import HeartbeatSerializer

        fields = set(HeartbeatSerializer().fields)

        assert "device" not in fields
        assert "device_id" not in fields


class TestTheServiceDirectly:
    def test_recording_returns_the_row_and_the_commands(
        self, device: Device, policy: CapturePolicy
    ) -> None:
        heartbeat, commands = record_heartbeat(
            device,
            reported_at=timezone.now(),
            agent_version="0.2.0",
            policy_version_applied=policy.version,
            spool_depth=3,
        )

        assert heartbeat.device == device
        assert heartbeat.spool_depth == 3
        assert commands == []

    def test_a_device_that_never_polled_is_told_to_fetch_its_policy(self, device: Device) -> None:
        _, commands = record_heartbeat(device, reported_at=timezone.now())

        assert commands == [AgentCommand.POLICY_CHANGED]

    def test_an_empty_agent_version_leaves_the_stored_one_alone(self, device: Device) -> None:
        """So a beat from a build that forgot to report its version does not
        erase what we knew."""
        Device.objects.filter(pk=device.pk).update(agent_version="0.1.0")
        device.refresh_from_db()

        record_heartbeat(device, reported_at=timezone.now(), agent_version="")

        device.refresh_from_db()
        assert device.agent_version == "0.1.0"

    def test_heartbeats_are_deletable(self, device: Device) -> None:
        """Unlike consent records and audit events. These are telemetry, and
        retention clears them after a week."""
        record_heartbeat(device, reported_at=timezone.now())

        Heartbeat.objects.all().delete()

        assert Heartbeat.objects.count() == 0


class TestReportingDroppedCaptures:
    """The spool may destroy data; it may not do so silently.

    A reviewer looking at a quiet hour has to be able to tell a person who did
    no work from an agent that crashed from a disk that filled
    (specs/constitution.md P3). The agent reports the stretch it destroyed, and
    this is where that becomes a record the timeline can draw.
    """

    @staticmethod
    def gap(
        *,
        minutes_ago: int = 60,
        length_minutes: int = 30,
        count: int = 31,
        bytes_freed: int = 8_000_000,
    ) -> dict[str, Any]:
        earliest = timezone.now() - timedelta(minutes=minutes_ago)
        return {
            "reason": CaptureGap.Reason.QUOTA_EXCEEDED,
            "dropped_at": timezone.now().isoformat(),
            "earliest_captured_at": earliest.isoformat(),
            "latest_captured_at": (earliest + timedelta(minutes=length_minutes)).isoformat(),
            "capture_count": count,
            "bytes_freed": bytes_freed,
        }

    def test_a_reported_gap_becomes_a_record(self, agent: APIClient, device: Device) -> None:
        response = beat(agent, dropped_captures=[self.gap()])

        assert response.status_code == 200, response.content
        assert response.json()["dropped_captures_recorded"] == 1
        recorded = CaptureGap.objects.get()
        assert recorded.device == device
        assert recorded.capture_count == 31
        assert recorded.bytes_freed == 8_000_000

    def test_the_record_keeps_the_window(self, agent: APIClient) -> None:
        """A count alone would say something went without saying when, and
        "some captures were lost today" explains nothing about a quiet hour."""
        beat(agent, dropped_captures=[self.gap(length_minutes=45)])

        assert CaptureGap.objects.get().window == timedelta(minutes=45)

    def test_a_heartbeat_with_no_drops_records_nothing(self, agent: APIClient) -> None:
        response = beat(agent)

        assert response.json()["dropped_captures_recorded"] == 0
        assert CaptureGap.objects.count() == 0

    def test_resending_the_same_gap_adds_no_second_record(self, agent: APIClient) -> None:
        """A heartbeat is retried, and the agent cannot know whether the one it
        never saw a response to arrived."""
        reported = self.gap()

        beat(agent, dropped_captures=[reported])
        second = beat(agent, dropped_captures=[reported])

        assert CaptureGap.objects.count() == 1
        assert second.json()["dropped_captures_recorded"] == 1

    def test_two_different_windows_are_two_records(self, agent: APIClient) -> None:
        beat(
            agent,
            dropped_captures=[
                self.gap(minutes_ago=120, length_minutes=20),
                self.gap(minutes_ago=60, length_minutes=20),
            ],
        )

        assert CaptureGap.objects.count() == 2

    def test_two_devices_keep_their_own_records(
        self, agent: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        other = make_device(organization, policy, fingerprint="fp-0002", hostname="WS-0002")
        reported = self.gap()

        beat(agent, dropped_captures=[reported])
        beat(agent_for(other), dropped_captures=[reported])

        assert CaptureGap.objects.count() == 2

    def test_the_drop_is_recorded_as_an_event_for_the_administrator(self, agent: APIClient) -> None:
        """The row is what the timeline draws; the event is what tells an
        administrator a workstation is losing data, which is a thing to act on
        rather than only to look at."""
        beat(agent, dropped_captures=[self.gap()])

        event = AuditEvent.objects.filter(action="device.captures_dropped").latest("occurred_at")
        assert event.detail["capture_count"] == 31

    def test_a_repeat_does_not_raise_a_second_alarm(self, agent: APIClient) -> None:
        reported = self.gap()

        beat(agent, dropped_captures=[reported])
        beat(agent, dropped_captures=[reported])

        assert AuditEvent.objects.filter(action="device.captures_dropped").count() == 1

    def test_a_backwards_window_is_refused(self, agent: APIClient) -> None:
        backwards = self.gap()
        backwards["latest_captured_at"] = backwards["earliest_captured_at"]
        backwards["earliest_captured_at"] = (timezone.now() + timedelta(hours=1)).isoformat()

        response = beat(agent, dropped_captures=[backwards])

        assert response.status_code == 400
        assert CaptureGap.objects.count() == 0

    def test_a_gap_of_no_captures_is_refused(self, agent: APIClient) -> None:
        """Nothing was lost, so there is nothing to explain."""
        response = beat(agent, dropped_captures=[self.gap(count=0)])

        assert response.status_code == 400

    def test_an_unknown_reason_is_refused(self, agent: APIClient) -> None:
        unknown = self.gap()
        unknown["reason"] = "the dog ate it"

        assert beat(agent, dropped_captures=[unknown]).status_code == 400

    def test_a_single_instant_gap_is_allowed(self, agent: APIClient) -> None:
        """One capture dropped covers no span of time, and refusing it would
        lose the explanation for exactly the smallest case."""
        instant = self.gap(count=1)
        instant["latest_captured_at"] = instant["earliest_captured_at"]

        response = beat(agent, dropped_captures=[instant])

        assert response.status_code == 200
        assert CaptureGap.objects.get().window == timedelta()

    def test_more_gaps_than_the_cap_are_truncated_rather_than_refused(
        self, agent: APIClient
    ) -> None:
        """A heartbeat must not be able to carry unbounded data, but refusing
        the whole beat would stop a struggling device reporting at all."""
        many = [self.gap(minutes_ago=600 - (i * 10), length_minutes=5) for i in range(30)]

        response = beat(agent, dropped_captures=many)

        assert response.status_code == 200
        assert CaptureGap.objects.count() == MAX_GAPS_PER_HEARTBEAT

    def test_an_unconsented_device_may_still_report_a_drop(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """It is the loss of data, not data about a person, and a device waiting
        for its user can still fill its disk."""
        unconsented = make_device(
            organization, policy, consented=False, fingerprint="fp-0002", hostname="WS-0002"
        )

        response = beat(agent_for(unconsented), dropped_captures=[self.gap()])

        assert response.status_code == 200
        assert CaptureGap.objects.count() == 1
