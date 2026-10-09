"""Milestone A: a pretend agent walks the whole sequence.

Every other test file checks one endpoint. This one checks that they fit
together in the order a real agent must use them, which is the thing unit tests
cannot show. The order is not incidental: a device enrols into
`pending_consent`, and until it has acknowledged the notice every capture is
refused, so a sequence that skipped consent would pass each endpoint
individually and fail on a real workstation.

The acceptance criterion for this milestone is deliberately narrow and
checkable (specs/plan.md V09): the harness enrols, consents, uploads, and what
it uploaded is in the database under the right device.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from fake_agent import AgentRefusedError, FakeAgent
from rest_framework.test import APIClient

from apps.activity.models import ActivityInterval, IntervalKind
from apps.activity.services import observed_duration, unobserved_duration
from apps.captures.models import CaptureGroup, LiveFrame, Screenshot
from apps.common.blobstore import get_blob_store
from apps.devices.models import Device, DeviceStatus, Heartbeat
from apps.devices.services import issue_enrollment_token
from apps.org.models import Organization
from apps.org.services import create_policy

DISCLOSURE = (
    "This workstation is monitored. Screenshots are captured periodically and "
    "reviewed by your manager. They are deleted after 30 days."
)

pytestmark = [pytest.mark.django_db, pytest.mark.integration]


@pytest.fixture(autouse=True)
def _isolated_media(settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = str(tmp_path / "media")


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme Logistics", slug="acme")


@pytest.fixture
def enrollment_code(organization: Organization) -> str:
    policy = create_policy(
        organization, disclosure_text=DISCLOSURE, capture_interval_seconds=60, activate=True
    )
    return issue_enrollment_token(organization, policy, note="harness").plaintext


@pytest.fixture
def agent(enrollment_code: str) -> FakeAgent:
    return FakeAgent(enrollment_code=enrollment_code, hostname="DEV-LAPTOP-01")


class TestTheAcceptanceCriterion:
    """Milestone A is complete when this passes."""

    def test_an_agent_enrols_consents_uploads_and_is_in_the_database(
        self, agent: FakeAgent
    ) -> None:
        result = agent.run_full_cycle()

        device = Device.objects.get(pk=result["device_id"])
        assert device.status == DeviceStatus.ACTIVE
        assert device.hostname == "DEV-LAPTOP-01"
        assert Screenshot.objects.filter(device=device).count() == 2
        assert ActivityInterval.objects.filter(device=device).count() == 4
        assert Heartbeat.objects.filter(device=device).count() == 1

    def test_the_uploaded_images_are_on_disk(self, agent: FakeAgent) -> None:
        """A row pointing at a missing file is a broken image a reviewer meets
        weeks later, so the acceptance test looks at the bytes."""
        agent.run_full_cycle()

        store = get_blob_store()
        for screenshot in Screenshot.objects.select_related("asset"):
            assert store.exists(screenshot.asset.sha256, "original")
            assert store.exists(screenshot.asset.sha256, "thumb")


class TestTheSequence:
    def test_the_device_starts_awaiting_consent(self, agent: FakeAgent) -> None:
        enrolment = agent.enroll()

        assert enrolment["device_status"] == DeviceStatus.PENDING_CONSENT

    def test_a_capture_before_consent_is_refused(self, agent: FakeAgent) -> None:
        """The order is the requirement, not a convention
        (specs/constitution.md P1)."""
        agent.enroll()

        with pytest.raises(AgentRefusedError, match="451"):
            agent.capture()

        assert Screenshot.objects.count() == 0

    def test_consent_turns_the_device_active(self, agent: FakeAgent) -> None:
        agent.enroll()
        agent.fetch_policy()

        consent = agent.accept_disclosure()

        assert consent["may_capture"] is True
        assert consent["device_status"] == DeviceStatus.ACTIVE

    def test_the_agent_learns_its_rules_from_the_server(self, agent: FakeAgent) -> None:
        """It is told the interval rather than assuming one."""
        enrolment = agent.enroll()

        assert enrolment["policy"]["capture_interval_seconds"] == 60
        assert enrolment["policy"]["disclosure_sha256"]

    def test_an_unchanged_policy_revalidates(self, agent: FakeAgent) -> None:
        """So a fleet polling every minute is not re-downloading rules that
        have not moved."""
        agent.enroll()
        agent.fetch_policy()

        again = agent.fetch_policy(revalidate=True)

        assert again.status_code == 304


class TestWhatTheHarnessProduces:
    def test_two_displays_are_one_moment(self, agent: FakeAgent) -> None:
        agent.enroll()
        agent.fetch_policy()
        agent.accept_disclosure()

        agent.capture(displays=2)

        assert CaptureGroup.objects.count() == 1
        assert Screenshot.objects.count() == 2

    def test_a_retried_capture_converges(self, agent: FakeAgent) -> None:
        """An agent that never saw the response sends it again."""
        agent.enroll()
        agent.fetch_policy()
        agent.accept_disclosure()
        group = "11111111-2222-3333-4444-555555555555"
        stamp = agent.stamp()

        first = agent.capture(group_id=group, captured_at=stamp)
        second = agent.capture(group_id=group, captured_at=stamp)

        assert first[0].status_code == 201
        assert second[0].status_code == 200
        assert second[0].json()["created"] is False
        assert Screenshot.objects.count() == 1

    def test_a_suppressed_moment_leaves_a_row_and_no_image(self, agent: FakeAgent) -> None:
        """Otherwise the timeline would show a hole, and a reviewer cannot tell
        a privacy rule from a broken agent (specs/constitution.md P3)."""
        agent.enroll()
        agent.fetch_policy()
        agent.accept_disclosure()

        agent.suppress_capture()

        assert CaptureGroup.objects.get().was_suppressed is True
        assert Screenshot.objects.count() == 0

    def test_the_live_frame_stays_out_of_history(self, agent: FakeAgent) -> None:
        agent.enroll()
        agent.fetch_policy()
        agent.accept_disclosure()

        agent.send_live_frame()

        assert LiveFrame.objects.count() == 1
        assert Screenshot.objects.count() == 0
        assert CaptureGroup.objects.count() == 0

    def test_the_reported_day_adds_up(self, agent: FakeAgent) -> None:
        """FR-T1: the durations sum to the elapsed time with no unattributed
        remainder, and FR-T3: a gap is a gap."""
        agent.enroll()
        agent.fetch_policy()
        agent.accept_disclosure()
        began = timezone.now() - timedelta(hours=2)

        agent.report_working_day(start=began)

        device = Device.objects.get(pk=agent.enrolled_device_id)
        window_end = began + timedelta(minutes=50)
        assert observed_duration(device, since=began, until=window_end) == timedelta(minutes=50)
        assert unobserved_duration(device, since=began, until=window_end) == timedelta()
        assert observed_duration(
            device, since=began, until=window_end, kind=IntervalKind.FOREGROUND
        ) == timedelta(minutes=45)
        assert observed_duration(
            device, since=began, until=window_end, kind=IntervalKind.IDLE
        ) == timedelta(minutes=5)

    def test_a_replayed_day_adds_nothing(self, agent: FakeAgent) -> None:
        agent.enroll()
        agent.fetch_policy()
        agent.accept_disclosure()
        began = timezone.now() - timedelta(hours=2)
        batch = agent.report_working_day(start=began).json()

        stored = ActivityInterval.objects.count()
        agent.report_intervals(
            [
                {
                    "client_interval_id": result["client_interval_id"],
                    "kind": row.kind,
                    "started_at": row.started_at.isoformat(),
                    "ended_at": row.ended_at.isoformat(),
                    "foreground_process": row.foreground_process,
                }
                for result, row in zip(
                    batch["results"],
                    ActivityInterval.objects.order_by("started_at"),
                    strict=True,
                )
            ]
        )

        assert ActivityInterval.objects.count() == stored

    def test_the_heartbeat_reports_a_healthy_agent(self, agent: FakeAgent) -> None:
        agent.enroll()
        agent.fetch_policy()
        agent.accept_disclosure()

        commands = agent.heartbeat(spool_depth=3)

        assert commands["commands"] == []
        assert Device.objects.get(pk=agent.enrolled_device_id).spool_depth == 3

    def test_an_agent_that_has_not_consented_is_told_to(self, agent: FakeAgent) -> None:
        agent.enroll()

        commands = agent.heartbeat()

        assert commands["commands"][0] == "consent_required"


class TestTheHarnessItself:
    def test_a_refusal_is_raised_rather_than_swallowed(self, agent: FakeAgent) -> None:
        """A harness that hid a refusal would turn a broken contract into a
        later, stranger failure somewhere else."""
        with pytest.raises(AgentRefusedError, match="The server refused to upload"):
            agent.enroll()
            agent.capture()

    def test_accepting_a_disclosure_it_never_fetched_is_refused(self, enrollment_code: str) -> None:
        fresh = FakeAgent(enrollment_code=enrollment_code)

        with pytest.raises(AgentRefusedError, match="Fetch the policy"):
            fresh.accept_disclosure()

    def test_the_harness_keeps_its_own_clock(self, agent: FakeAgent) -> None:
        """So a test can skew it and watch the server measure the drift, rather
        than the two sharing one notion of now."""
        agent.enroll()
        agent.fetch_policy()
        agent.accept_disclosure()
        agent.clock_offset = timedelta(hours=2)

        commands = agent.heartbeat()

        assert "clock_skewed" in commands["commands"]
        assert Heartbeat.objects.latest("received_at").clock_offset_ms > 7_000_000

    def test_two_harnesses_are_two_devices(self, organization: Organization) -> None:
        """Each derives its own machine fingerprint, so a test can run a small
        fleet."""
        policy = create_policy(organization, disclosure_text=DISCLOSURE, activate=True)

        for index in range(3):
            code = issue_enrollment_token(organization, policy).plaintext
            FakeAgent(enrollment_code=code, hostname=f"WS-{index:04d}").run_full_cycle()

        assert Device.objects.count() == 3
        assert Screenshot.objects.count() == 6

    def test_the_harness_imports_no_application_services(self) -> None:
        """If it called store_capture directly it would prove the database
        works and say nothing about the contract the C# client implements.

        Checked on what the module imports rather than on its text, because a
        docstring that mentions a function is not a call to it.
        """
        import ast
        import inspect

        import fake_agent

        tree = ast.parse(inspect.getsource(fake_agent))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
            elif isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)

        assert not [name for name in imported if name.startswith("apps.")]

    def test_the_harness_holds_no_privileged_knowledge(self) -> None:
        """It is handed an enrolment code, exactly as a real agent is, and
        learns the rest from responses."""
        fields = set(FakeAgent.__dataclass_fields__)

        assert "enrollment_code" in fields
        assert not {"organization", "policy_object", "device"} & fields


class TestAFleet:
    def test_several_agents_do_not_see_each_other(self, organization: Organization) -> None:
        """Each device's data is its own, and the device comes from the token
        rather than from anything in a request body (FR-S2)."""
        policy = create_policy(organization, disclosure_text=DISCLOSURE, activate=True)
        agents = []
        for index in range(3):
            code = issue_enrollment_token(organization, policy).plaintext
            harness = FakeAgent(enrollment_code=code, hostname=f"WS-{index:04d}")
            harness.run_full_cycle()
            agents.append(harness)

        for harness in agents:
            device = Device.objects.get(pk=harness.enrolled_device_id)
            assert Screenshot.objects.filter(device=device).count() == 2
            assert LiveFrame.objects.filter(device=device).count() == 1

    def test_one_agent_cannot_claim_another_s_capture_moment(
        self, organization: Organization
    ) -> None:
        policy = create_policy(organization, disclosure_text=DISCLOSURE, activate=True)
        first = FakeAgent(
            enrollment_code=issue_enrollment_token(organization, policy).plaintext,
            hostname="WS-0001",
        )
        second = FakeAgent(
            enrollment_code=issue_enrollment_token(organization, policy).plaintext,
            hostname="WS-0002",
        )
        first.run_full_cycle()
        second.enroll()
        second.fetch_policy()
        second.accept_disclosure()
        stolen = str(CaptureGroup.objects.get().pk)

        with pytest.raises(AgentRefusedError, match="403"):
            second.capture(group_id=stolen)


class TestNothingLeaksWithoutAToken:
    def test_an_unauthenticated_client_reaches_nothing(self) -> None:
        """Checked here as well as per endpoint, because this is the property
        that holds the whole agent surface together."""
        from django.urls import reverse

        client = APIClient()

        for path in (
            reverse("agent:policy"),
            reverse("agent:consent"),
            reverse("agent:heartbeat"),
            reverse("captures:upload"),
            reverse("captures:live_frame"),
            reverse("activity:events"),
        ):
            for method in (client.get, client.post, client.put):
                response = method(path)
                assert response.status_code in (401, 405), f"{path} allowed {method.__name__}"
