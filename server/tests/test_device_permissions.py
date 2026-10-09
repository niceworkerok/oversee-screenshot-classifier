"""What an authenticated device is allowed to do.

The important cases are the refusals, and that each one carries its own code.
The agent has to tell "stop permanently" from "wait for the user to acknowledge
the notice" without reading English, so a generic 403 would be useless to it.
"""

from __future__ import annotations

from typing import ClassVar

import pytest
from django.utils import timezone
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView

from apps.audit.models import AuditEvent
from apps.common.errors import ErrorCode
from apps.devices.api import AgentAPIView, CapturingAgentAPIView
from apps.devices.auth import DeviceJWTAuthentication, issue_device_tokens
from apps.devices.models import ConsentRecord, Device, DeviceStatus
from apps.devices.permissions import reject_cross_device_write
from apps.org.models import CapturePolicy, Organization
from apps.org.services import create_policy

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

pytestmark = pytest.mark.django_db

factory = APIRequestFactory()


class PolicyLikeView(AgentAPIView):
    """Stands in for the policy endpoint: readable before consent."""

    def get(self, request: object) -> Response:
        return Response({"ok": True})


class UploadLikeView(CapturingAgentAPIView):
    """Stands in for the capture endpoint: needs consent."""

    def post(self, request: object) -> Response:
        return Response({"ok": True})


class EchoDeviceView(CapturingAgentAPIView):
    """Takes a device id from the body, the way a careless serializer might."""

    def post(self, request: Request) -> Response:
        payload = request.data if isinstance(request.data, dict) else {}
        reject_cross_device_write(request, payload.get("device_id"))
        return Response({"ok": True})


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
    status: DeviceStatus = DeviceStatus.ACTIVE,
    fingerprint: str = "fp-0001",
    hostname: str = "WS-0001",
) -> Device:
    device = Device(
        organization=organization,
        policy=policy,
        hostname=hostname,
        machine_fingerprint=fingerprint,
        status=status,
    )
    if status == DeviceStatus.REVOKED:
        device.revoked_at = timezone.now()
    device.save()

    if status == DeviceStatus.ACTIVE:
        # An active device has, by definition, acknowledged the notice. The
        # capture gate checks the record rather than the status alone, so a
        # device built without one is refused — which is the point.
        ConsentRecord.objects.create(
            device=device,
            policy=policy,
            disclosure_sha256=policy.disclosure_sha256,
            acknowledged_at=timezone.now(),
        )
    return device


def call(view: type[APIView], device: Device, method: str = "get", **body: object) -> Response:
    token = issue_device_tokens(device).access_token
    builder = getattr(factory, method)
    request = builder(
        "/api/v1/agent/test",
        body or None,
        format="json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    return view.as_view()(request)


def body_code(response: Response) -> str:
    response.render()
    import json

    return json.loads(response.content)["code"]


class TestEnrolledDeviceAccess:
    def test_an_active_device_is_allowed(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        device = make_device(organization, policy)

        assert call(PolicyLikeView, device).status_code == 200

    def test_a_device_awaiting_consent_can_still_read_policy(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """It has to: the disclosure it must show comes from the policy."""
        device = make_device(organization, policy, status=DeviceStatus.PENDING_CONSENT)

        assert call(PolicyLikeView, device).status_code == 200

    @pytest.mark.parametrize("status", [DeviceStatus.REVOKED, DeviceStatus.DECOMMISSIONED])
    def test_a_withdrawn_device_is_refused_with_device_revoked(
        self, organization: Organization, policy: CapturePolicy, status: DeviceStatus
    ) -> None:
        """Both statuses mean the same thing to the agent — stop and purge — so
        they share one code."""
        device = make_device(organization, policy, status=status)

        response = call(PolicyLikeView, device)

        assert response.status_code == 403
        assert body_code(response) == ErrorCode.DEVICE_REVOKED.value

    def test_a_request_without_a_device_token_is_refused(self) -> None:
        request = factory.get("/api/v1/agent/test")

        response = PolicyLikeView.as_view()(request)

        assert response.status_code == 401
        assert body_code(response) == ErrorCode.AUTHENTICATION_REQUIRED.value


class TestConsentGate:
    def test_a_consented_device_may_upload(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        device = make_device(organization, policy, status=DeviceStatus.ACTIVE)

        assert call(UploadLikeView, device, method="post").status_code == 200

    def test_a_device_awaiting_consent_may_not_upload(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """This is what makes "no capture before the person has been told" true
        on the server, rather than a promise the agent makes about itself
        (specs/constitution.md P1)."""
        device = make_device(organization, policy, status=DeviceStatus.PENDING_CONSENT)

        response = call(UploadLikeView, device, method="post")

        assert response.status_code == 451
        assert body_code(response) == ErrorCode.CONSENT_REQUIRED.value

    def test_a_withdrawn_device_is_refused_before_the_consent_check(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Revocation is the more useful answer: re-consenting would not help."""
        device = make_device(organization, policy, status=DeviceStatus.REVOKED)

        response = call(UploadLikeView, device, method="post")

        assert body_code(response) == ErrorCode.DEVICE_REVOKED.value


class TestCrossDeviceWrite:
    def test_cross_device_write_rejected(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """A device may only write its own data (specs/spec.md FR-S2)."""
        device_a = make_device(organization, policy, fingerprint="fp-a", hostname="WS-A")
        device_b = make_device(organization, policy, fingerprint="fp-b", hostname="WS-B")

        response = call(EchoDeviceView, device_a, method="post", device_id=str(device_b.pk))

        assert response.status_code == 403
        assert body_code(response) == ErrorCode.CROSS_DEVICE_WRITE.value

    def test_the_attempt_is_recorded_as_a_security_event(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        device_a = make_device(organization, policy, fingerprint="fp-a", hostname="WS-A")
        device_b = make_device(organization, policy, fingerprint="fp-b", hostname="WS-B")

        call(EchoDeviceView, device_a, method="post", device_id=str(device_b.pk))

        event = AuditEvent.objects.filter(action="security.cross_device_write").first()
        assert event is not None
        assert event.detail["authenticated_device"] == str(device_a.pk)
        assert event.detail["claimed_device"] == str(device_b.pk)

    def test_naming_your_own_device_is_fine(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        device = make_device(organization, policy)

        response = call(EchoDeviceView, device, method="post", device_id=str(device.pk))

        assert response.status_code == 200

    def test_omitting_the_device_id_is_fine(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """The usual case: the device comes from the token, not the body."""
        device = make_device(organization, policy)

        assert call(EchoDeviceView, device, method="post", other="value").status_code == 200


class TestWiring:
    def test_device_authentication_is_not_a_global_default(self) -> None:
        """A global default would mean every view in the project accepted a
        device token, including the dashboard, so a mistake in one place would
        widen what a stolen agent credential reaches."""
        from django.conf import settings

        defaults = settings.REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"]
        assert not any("DeviceJWT" in entry for entry in defaults)

    def test_the_agent_base_view_attaches_device_authentication(self) -> None:
        assert DeviceJWTAuthentication in AgentAPIView.authentication_classes

    def test_the_capturing_base_view_adds_the_consent_requirement(self) -> None:
        from apps.devices.permissions import DeviceMayCapture

        assert tuple(CapturingAgentAPIView.permission_classes) == (DeviceMayCapture,)


class TestNoAccidentalExposure:
    unrelated: ClassVar[list] = []

    def test_a_plain_drf_view_does_not_accept_a_device_token(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """The project default is session auth and IsAuthenticated, so a device
        token presented to an ordinary view authenticates nobody."""
        from rest_framework.views import APIView

        class OrdinaryView(APIView):
            def get(self, request: object) -> Response:
                return Response({"ok": True})

        device = make_device(organization, policy)
        token = issue_device_tokens(device).access_token
        request = factory.get("/api/v1/anything", HTTP_AUTHORIZATION=f"Bearer {token}")

        response = OrdinaryView.as_view()(request)

        assert response.status_code == 401
