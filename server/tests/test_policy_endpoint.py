"""Fetching policy, and how a rule change reaches a running agent.

The interesting behaviour is not the happy path but the handover: an
administrator activates a new version, the agent picks it up, and if the
wording changed the agent is told it must show the notice again before it may
carry on capturing.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.common.errors import ErrorCode
from apps.devices.auth import issue_device_tokens
from apps.devices.models import ConsentRecord, Device, DeviceStatus
from apps.devices.services import policy_etag, record_consent
from apps.org.models import CapturePolicy, Organization
from apps.org.services import clone_to_new_version, create_policy

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."
NEW_DISCLOSURE = DISCLOSURE + " Your manager reviews these weekly."

pytestmark = pytest.mark.django_db


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme Logistics", slug="acme")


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
        status=DeviceStatus.PENDING_CONSENT,
    )


def agent_for(device: Device) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_device_tokens(device).access_token}")
    return client


@pytest.fixture
def agent(device: Device) -> APIClient:
    return agent_for(device)


def consent_to(device: Device) -> ConsentRecord:
    return record_consent(
        device,
        disclosure_sha256=device.policy.disclosure_sha256,
        acknowledged_at=timezone.now(),
    )


class TestFetchingPolicy:
    def test_the_rules_come_back(self, agent: APIClient, policy: CapturePolicy) -> None:
        response = agent.get(reverse("agent:policy"))

        assert response.status_code == 200
        assert response.json()["policy"]["policy_version"] == policy.version

    def test_a_device_awaiting_consent_can_read_it(self, agent: APIClient, device: Device) -> None:
        """It has to: the notice the agent must show comes from here."""
        assert device.status == DeviceStatus.PENDING_CONSENT

        response = agent.get(reverse("agent:policy"))

        assert response.status_code == 200
        assert response.json()["policy"]["disclosure_text"] == DISCLOSURE

    def test_it_says_whether_the_notice_must_be_shown(
        self, agent: APIClient, device: Device
    ) -> None:
        """So the agent need not attempt an upload and be refused in order to
        find out."""
        assert agent.get(reverse("agent:policy")).json()["consent_required"] is True

        consent_to(device)

        assert agent.get(reverse("agent:policy")).json()["consent_required"] is False

    def test_the_poll_is_recorded_against_the_device(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        agent.get(reverse("agent:policy"))

        device.refresh_from_db()
        assert device.policy_version_applied == policy.version
        assert device.is_policy_stale is False

    def test_a_revoked_device_is_refused(self, device: Device) -> None:
        device.status = DeviceStatus.REVOKED
        device.revoked_at = timezone.now()
        device.save()

        response = agent_for(device).get(reverse("agent:policy"))

        assert response.status_code == 403
        assert response.json()["code"] == ErrorCode.DEVICE_REVOKED.value

    def test_an_unauthenticated_request_is_refused(self) -> None:
        assert APIClient().get(reverse("agent:policy")).status_code == 401


class TestRevalidation:
    def test_an_etag_is_returned(self, agent: APIClient, policy: CapturePolicy) -> None:
        response = agent.get(reverse("agent:policy"))

        assert response["ETag"] == policy_etag(policy)

    def test_an_unchanged_policy_answers_304(self, agent: APIClient, policy: CapturePolicy) -> None:
        """Agents poll every few minutes; sending the whole document each time
        would be wasted bandwidth on every workstation."""
        first = agent.get(reverse("agent:policy"))

        second = agent.get(reverse("agent:policy"), HTTP_IF_NONE_MATCH=first["ETag"])

        assert second.status_code == 304
        assert second["ETag"] == first["ETag"]

    def test_a_stale_etag_gets_the_whole_document(
        self, agent: APIClient, policy: CapturePolicy
    ) -> None:
        response = agent.get(reverse("agent:policy"), HTTP_IF_NONE_MATCH='W/"0-deadbeef"')

        assert response.status_code == 200
        assert "policy" in response.json()

    def test_the_tag_changes_when_a_setting_changes(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        before = agent.get(reverse("agent:policy"))["ETag"]
        clone_to_new_version(policy, capture_interval_seconds=30, activate=True)

        after = agent.get(reverse("agent:policy"))["ETag"]

        assert after != before

    def test_the_tag_changes_when_the_wording_changes(
        self, agent: APIClient, policy: CapturePolicy
    ) -> None:
        before = agent.get(reverse("agent:policy"))["ETag"]
        clone_to_new_version(policy, disclosure_text=NEW_DISCLOSURE, activate=True)

        after = agent.get(reverse("agent:policy"))["ETag"]

        assert after != before


class TestARuleChangeReachingTheFleet:
    def test_the_device_moves_to_the_active_version(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        newer = clone_to_new_version(policy, capture_interval_seconds=30, activate=True)

        body = agent.get(reverse("agent:policy")).json()

        device.refresh_from_db()
        assert device.policy == newer
        assert body["policy"]["capture_interval_seconds"] == 30

    def test_the_move_is_recorded(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        newer = clone_to_new_version(policy, capture_interval_seconds=30, activate=True)

        agent.get(reverse("agent:policy"))

        event = AuditEvent.objects.filter(action="device.policy_changed").first()
        assert event is not None
        assert event.detail["from_version"] == policy.version
        assert event.detail["to_version"] == newer.version

    def test_a_setting_change_does_not_require_re_acknowledgement(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        """Making somebody click again because an interval moved is noise that
        teaches people to dismiss the dialog."""
        consent_to(device)
        clone_to_new_version(policy, capture_interval_seconds=30, activate=True)

        body = agent.get(reverse("agent:policy")).json()

        assert body["consent_required"] is False

    def test_changed_wording_does_require_re_acknowledgement(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        """This is the handover that matters: what people are told changed, so
        they have to be told again before capture resumes (FR-C1)."""
        consent_to(device)
        clone_to_new_version(policy, disclosure_text=NEW_DISCLOSURE, activate=True)

        body = agent.get(reverse("agent:policy")).json()

        assert body["consent_required"] is True
        assert body["policy"]["disclosure_text"] == NEW_DISCLOSURE

    def test_capture_is_refused_until_the_new_notice_is_acknowledged(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        from rest_framework.response import Response as DRFResponse
        from rest_framework.test import APIRequestFactory

        from apps.devices.api import CapturingAgentAPIView

        class ProbeView(CapturingAgentAPIView):
            def post(self, request: object) -> DRFResponse:
                return DRFResponse({"ok": True})

        consent_to(device)
        clone_to_new_version(policy, disclosure_text=NEW_DISCLOSURE, activate=True)
        agent.get(reverse("agent:policy"))

        request = APIRequestFactory().post(
            "/api/v1/agent/probe",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {issue_device_tokens(device).access_token}",
        )
        response = ProbeView.as_view()(request)

        assert response.status_code == 451

    def test_acknowledging_the_new_wording_restores_capture(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        consent_to(device)
        clone_to_new_version(policy, disclosure_text=NEW_DISCLOSURE, activate=True)
        agent.get(reverse("agent:policy"))
        device.refresh_from_db()

        consent_to(device)

        assert agent.get(reverse("agent:policy")).json()["consent_required"] is False


class TestNoActivePolicy:
    def test_the_device_keeps_the_rules_it_has(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        """An agent with no rules would have to stop monitoring or invent its
        own. Continuing under rules that were approved is better than both."""
        CapturePolicy.objects.filter(pk=policy.pk).update(is_active=False)

        response = agent.get(reverse("agent:policy"))

        assert response.status_code == 200
        assert response.json()["policy"]["policy_version"] == policy.version

    def test_the_device_is_not_moved(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        CapturePolicy.objects.filter(pk=policy.pk).update(is_active=False)

        agent.get(reverse("agent:policy"))

        device.refresh_from_db()
        assert device.policy == policy


class TestTheDocumentIsComplete:
    def test_every_behavioural_field_is_served(
        self, agent: APIClient, policy: CapturePolicy
    ) -> None:
        """An agent holds no defaults of its own (FR-L1)."""
        document: dict[str, Any] = agent.get(reverse("agent:policy")).json()["policy"]

        for field in CapturePolicy.BEHAVIOURAL_FIELDS:
            assert field in document, field

    def test_the_digest_matches_the_text_served(
        self, agent: APIClient, policy: CapturePolicy
    ) -> None:
        """The agent sends this digest back with the acknowledgement, so a
        mismatch here would make consent impossible to record."""
        document = agent.get(reverse("agent:policy")).json()["policy"]

        assert document["disclosure_sha256"] == policy.disclosure_sha256
