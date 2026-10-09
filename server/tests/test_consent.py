"""The consent gate.

This is the control the whole product rests on: nothing is stored about a
person until they have been shown what is collected. So the tests check it from
both sides — that an unconsented device really cannot upload, and that
acknowledging the wrong wording does not count.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.common.errors import ErrorCode
from apps.devices.api import CapturingAgentAPIView
from apps.devices.auth import issue_device_tokens
from apps.devices.models import ConsentImmutableError, ConsentRecord, Device, DeviceStatus
from apps.devices.services import (
    StaleDisclosureError,
    consent_is_current,
    record_consent,
)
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


@pytest.fixture
def device(organization: Organization, policy: CapturePolicy) -> Device:
    return Device.objects.create(
        organization=organization,
        policy=policy,
        hostname="WS-0001",
        machine_fingerprint="fp-0001",
        status=DeviceStatus.PENDING_CONSENT,
    )


@pytest.fixture
def agent(device: Device) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_device_tokens(device).access_token}")
    return client


def consent_payload(policy: CapturePolicy, **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "disclosure_sha256": policy.disclosure_sha256,
        "acknowledged_at": timezone.now().isoformat(),
        "os_username": "ACME\\dana",
        "agent_version": "0.1.0",
    }
    payload.update(overrides)
    return payload


def code_of(response: Any) -> str:
    """The test client returns a Django response, which carries .json()."""
    return response.json()["code"]


class TestTheGate:
    def test_a_newly_enrolled_device_cannot_capture(self, device: Device) -> None:
        assert device.status == DeviceStatus.PENDING_CONSENT
        assert consent_is_current(device) is False

    def test_consent_opens_the_gate(self, device: Device, policy: CapturePolicy) -> None:
        record_consent(
            device,
            disclosure_sha256=policy.disclosure_sha256,
            acknowledged_at=timezone.now(),
        )

        device.refresh_from_db()
        assert device.status == DeviceStatus.ACTIVE
        assert consent_is_current(device) is True

    def test_moving_a_device_to_new_wording_closes_the_gate_again(
        self, device: Device, policy: CapturePolicy
    ) -> None:
        """A device that accepted version 1 and has been moved to version 2 is
        active but has not seen the current notice (specs/spec.md FR-C1)."""
        record_consent(
            device,
            disclosure_sha256=policy.disclosure_sha256,
            acknowledged_at=timezone.now(),
        )
        newer = clone_to_new_version(
            policy, disclosure_text=DISCLOSURE + " Reviewed weekly by your manager.", activate=True
        )

        device.policy = newer
        device.save(update_fields=["policy"])

        assert device.status == DeviceStatus.ACTIVE
        assert consent_is_current(device) is False

    def test_a_policy_change_that_leaves_the_wording_alone_keeps_consent(
        self, device: Device, policy: CapturePolicy
    ) -> None:
        """Only the notice matters here. Tightening an interval does not need
        re-acknowledgement; changing what people are told does."""
        record_consent(
            device,
            disclosure_sha256=policy.disclosure_sha256,
            acknowledged_at=timezone.now(),
        )
        newer = clone_to_new_version(policy, capture_interval_seconds=30, activate=True)

        device.policy = newer
        device.save(update_fields=["policy"])

        assert consent_is_current(device) is True


class TestStaleWording:
    def test_acknowledging_different_wording_is_refused(self, device: Device) -> None:
        """A consent record is the answer to "was this person shown what we
        collect", and a digest for text nobody serves would make it false."""
        with pytest.raises(StaleDisclosureError):
            record_consent(
                device,
                disclosure_sha256="0" * 64,
                acknowledged_at=timezone.now(),
            )

    def test_a_refusal_leaves_no_record_and_no_capture(self, device: Device) -> None:
        with pytest.raises(StaleDisclosureError):
            record_consent(device, disclosure_sha256="0" * 64, acknowledged_at=timezone.now())

        device.refresh_from_db()
        assert ConsentRecord.objects.count() == 0
        assert device.status == DeviceStatus.PENDING_CONSENT

    def test_a_refusal_is_recorded(self, device: Device) -> None:
        with pytest.raises(StaleDisclosureError):
            record_consent(device, disclosure_sha256="0" * 64, acknowledged_at=timezone.now())

        event = AuditEvent.objects.filter(action="device.consent_rejected").first()
        assert event is not None
        assert event.detail["reason"] == "stale_disclosure"


class TestTheRecordIsEvidence:
    def test_it_stores_which_wording_was_read(self, device: Device, policy: CapturePolicy) -> None:
        record = record_consent(
            device,
            disclosure_sha256=policy.disclosure_sha256,
            acknowledged_at=timezone.now(),
            os_username="ACME\\dana",
        )

        assert record.disclosure_sha256 == policy.disclosure_sha256
        assert record.policy == policy
        assert record.os_username == "ACME\\dana"

    def test_it_separates_when_accepted_from_when_received(
        self, device: Device, policy: CapturePolicy
    ) -> None:
        accepted = timezone.now() - timedelta(minutes=10)

        record = record_consent(
            device, disclosure_sha256=policy.disclosure_sha256, acknowledged_at=accepted
        )

        assert record.acknowledged_at == accepted
        assert record.received_at > accepted

    def test_it_cannot_be_changed(self, device: Device, policy: CapturePolicy) -> None:
        record = record_consent(
            device, disclosure_sha256=policy.disclosure_sha256, acknowledged_at=timezone.now()
        )
        record.os_username = "somebody-else"

        with pytest.raises(ConsentImmutableError):
            record.save()

    def test_it_cannot_be_deleted(self, device: Device, policy: CapturePolicy) -> None:
        record = record_consent(
            device, disclosure_sha256=policy.disclosure_sha256, acknowledged_at=timezone.now()
        )

        with pytest.raises(ConsentImmutableError):
            record.delete()

    def test_retrying_does_not_create_a_second_acknowledgement(
        self, device: Device, policy: CapturePolicy
    ) -> None:
        """An agent whose response was lost retries, and must converge on the
        existing row."""
        for _ in range(3):
            record_consent(
                device,
                disclosure_sha256=policy.disclosure_sha256,
                acknowledged_at=timezone.now(),
            )

        assert ConsentRecord.objects.filter(device=device).count() == 1

    def test_the_acknowledged_policy_cannot_be_deleted(
        self, device: Device, policy: CapturePolicy
    ) -> None:
        """Otherwise the consent would point at nothing."""
        from django.db.models import ProtectedError

        record_consent(
            device, disclosure_sha256=policy.disclosure_sha256, acknowledged_at=timezone.now()
        )

        with pytest.raises(ProtectedError):
            policy.delete()

    def test_consent_freezes_the_policy_version(
        self, device: Device, policy: CapturePolicy
    ) -> None:
        """The wording somebody agreed to must not be editable afterwards."""
        record_consent(
            device, disclosure_sha256=policy.disclosure_sha256, acknowledged_at=timezone.now()
        )

        assert policy.is_referenced is True


class TestTheEndpoint:
    def test_a_device_awaiting_consent_can_post_it(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        """It has to be reachable before consent: this is how a device stops
        awaiting it."""
        response = agent.post(reverse("agent:consent"), consent_payload(policy), format="json")

        assert response.status_code == 200
        assert response.json()["device_status"] == DeviceStatus.ACTIVE
        assert response.json()["may_capture"] is True

    def test_the_record_is_created(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        agent.post(reverse("agent:consent"), consent_payload(policy), format="json")

        assert ConsentRecord.objects.filter(device=device).count() == 1

    def test_the_source_address_is_recorded(self, agent: APIClient, policy: CapturePolicy) -> None:
        agent.post(
            reverse("agent:consent"),
            consent_payload(policy),
            format="json",
            REMOTE_ADDR="198.51.100.4",
        )

        record = ConsentRecord.objects.first()
        assert record is not None
        assert record.source_ip == "198.51.100.4"

    def test_stale_wording_is_a_validation_failure(
        self, agent: APIClient, policy: CapturePolicy
    ) -> None:
        """The agent's job is to fetch the policy again and re-show the notice,
        not to stop and wait for a person."""
        response = agent.post(
            reverse("agent:consent"),
            consent_payload(policy, disclosure_sha256="0" * 64),
            format="json",
        )

        assert response.status_code == 400
        assert code_of(response) == ErrorCode.VALIDATION_ERROR.value

    @pytest.mark.parametrize(
        "bad",
        [
            {"disclosure_sha256": "not-a-digest"},
            {"disclosure_sha256": ""},
            {"acknowledged_at": "not-a-date"},
        ],
    )
    def test_a_malformed_payload_is_refused(
        self, agent: APIClient, policy: CapturePolicy, bad: dict[str, object]
    ) -> None:
        response = agent.post(
            reverse("agent:consent"), consent_payload(policy, **bad), format="json"
        )

        assert response.status_code == 400

    def test_an_acknowledgement_from_the_future_is_refused(
        self, agent: APIClient, policy: CapturePolicy
    ) -> None:
        """Accepting it would place the acknowledgement after captures it is
        supposed to precede."""
        tomorrow = (timezone.now() + timedelta(days=2)).isoformat()

        response = agent.post(
            reverse("agent:consent"),
            consent_payload(policy, acknowledged_at=tomorrow),
            format="json",
        )

        assert response.status_code == 400

    def test_the_payload_carries_no_device_identifier(self) -> None:
        """The device comes from the token and nothing else, so there is no
        field an agent could set to write another device's data."""
        from apps.devices.serializers import ConsentSerializer

        assert "device" not in ConsentSerializer().fields
        assert "device_id" not in ConsentSerializer().fields

    def test_an_unauthenticated_request_is_refused(self, policy: CapturePolicy) -> None:
        response = APIClient().post(
            reverse("agent:consent"), consent_payload(policy), format="json"
        )

        assert response.status_code == 401

    def test_a_revoked_device_is_refused(self, device: Device, policy: CapturePolicy) -> None:
        """Re-consenting would not help a device that has been withdrawn."""
        device.status = DeviceStatus.REVOKED
        device.revoked_at = timezone.now()
        device.save()
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {issue_device_tokens(device).access_token}")

        response = client.post(reverse("agent:consent"), consent_payload(policy), format="json")

        assert response.status_code == 403
        assert code_of(response) == ErrorCode.DEVICE_REVOKED.value


class TestCaptureIsGatedOnConsent:
    def test_the_capturing_base_view_refuses_without_consent(
        self, agent: APIClient, device: Device
    ) -> None:
        from django.urls import path  # noqa: F401

        class ProbeView(CapturingAgentAPIView):
            def post(self, request: object) -> Response:
                return Response({"ok": True})

        from rest_framework.test import APIRequestFactory

        factory = APIRequestFactory()
        request = factory.post(
            "/api/v1/agent/probe",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {issue_device_tokens(device).access_token}",
        )

        response = ProbeView.as_view()(request)
        response.render()

        assert response.status_code == 451

    def test_it_allows_the_same_device_after_consent(
        self, agent: APIClient, device: Device, policy: CapturePolicy
    ) -> None:
        agent.post(reverse("agent:consent"), consent_payload(policy), format="json")

        class ProbeView(CapturingAgentAPIView):
            def post(self, request: object) -> Response:
                return Response({"ok": True})

        from rest_framework.test import APIRequestFactory

        factory = APIRequestFactory()
        request = factory.post(
            "/api/v1/agent/probe",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {issue_device_tokens(device).access_token}",
        )

        response = ProbeView.as_view()(request)

        assert response.status_code == 200
