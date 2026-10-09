"""Uploading a capture over HTTP.

The end of milestone A: an authenticated, consented agent sends a screenshot
and it is stored. The refusals are checked through the endpoint too, because
the error code is the contract the agent branches on.
"""

from __future__ import annotations

import hashlib
import io
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.captures.models import CaptureGroup, CaptureReason, Screenshot, SuppressionReason
from apps.common.blobstore import get_blob_store
from apps.common.errors import ErrorCode
from apps.devices.auth import issue_device_tokens
from apps.devices.models import Device, DeviceStatus
from apps.devices.services import record_consent
from apps.org.models import CapturePolicy, Organization
from apps.org.services import create_policy

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

pytestmark = pytest.mark.django_db


def make_png(width: int = 400, height: int = 300, colour: str = "navy") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def _isolated_media(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = str(tmp_path / "media")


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


def upload_body(image: bytes | None = None, **overrides: Any) -> dict[str, Any]:
    data = make_png() if image is None else image
    body: dict[str, Any] = {
        "group_id": str(uuid.uuid4()),
        "captured_at": timezone.now().isoformat(),
        "reason": CaptureReason.INTERVAL,
        "display_index": 0,
        "display_count": 1,
        "device_timezone": "Europe/London",
        "foreground_process": "Code.exe",
        "foreground_title": "services.py - oversee",
        "sha256": hashlib.sha256(data).hexdigest(),
        "image": SimpleUploadedFile("capture.png", data, content_type="image/png"),
    }
    body.update(overrides)
    return body


def post(client: APIClient, **overrides: Any) -> Any:
    return client.post(reverse("captures:upload"), upload_body(**overrides), format="multipart")


class TestStoringACapture:
    def test_a_screenshot_is_stored(self, agent: APIClient) -> None:
        response = post(agent)

        assert response.status_code == 201
        assert Screenshot.objects.count() == 1

    def test_the_response_names_what_was_stored(self, agent: APIClient) -> None:
        response = post(agent)

        body = response.json()
        assert body["created"] is True
        assert body["screenshot_id"]
        assert body["display_index"] == 0

    def test_the_bytes_reach_the_store(self, agent: APIClient) -> None:
        post(agent)

        screenshot = Screenshot.objects.get()
        store = get_blob_store()
        assert store.exists(screenshot.asset.sha256, "original")
        assert store.exists(screenshot.asset.sha256, "thumb")

    def test_the_capture_belongs_to_the_authenticated_device(
        self, agent: APIClient, device: Device
    ) -> None:
        """The device comes from the token, never from the body."""
        post(agent)

        assert Screenshot.objects.get().device == device

    def test_the_foreground_context_is_kept(self, agent: APIClient) -> None:
        """This is what the time categorisation is later built from."""
        post(agent)

        group = CaptureGroup.objects.get()
        assert group.foreground_process == "Code.exe"
        assert group.foreground_title == "services.py - oversee"

    def test_two_displays_share_one_group(self, agent: APIClient) -> None:
        group_id = str(uuid.uuid4())

        post(agent, group_id=group_id, display_index=0, display_count=2)
        post(
            agent,
            group_id=group_id,
            display_index=1,
            display_count=2,
            image=make_png(colour="olive"),
        )

        assert CaptureGroup.objects.count() == 1
        assert Screenshot.objects.count() == 2

    def test_the_device_s_last_capture_time_is_updated(
        self, agent: APIClient, device: Device
    ) -> None:
        post(agent)

        device.refresh_from_db()
        assert device.last_capture_at is not None


class TestRetrying:
    def test_the_same_capture_twice_returns_the_first(self, agent: APIClient) -> None:
        """So an agent that never saw a response can retry and then delete its
        local copy."""
        group_id = str(uuid.uuid4())
        image = make_png()

        first = post(agent, group_id=group_id, image=image)
        second = post(agent, group_id=group_id, image=image)

        assert first.status_code == 201
        assert second.status_code == 200
        assert second.json()["created"] is False
        assert first.json()["screenshot_id"] == second.json()["screenshot_id"]
        assert Screenshot.objects.count() == 1


class TestRefusals:
    def test_a_wrong_digest(self, agent: APIClient) -> None:
        response = post(agent, sha256="0" * 64)

        assert response.status_code == 409
        assert response.json()["code"] == ErrorCode.DIGEST_MISMATCH.value

    def test_a_file_that_is_not_an_image(self, agent: APIClient) -> None:
        junk = b"this is not an image at all"

        response = post(
            agent,
            image=junk,
            sha256=hashlib.sha256(junk).hexdigest(),
        )

        assert response.status_code == 400
        assert response.json()["code"] == ErrorCode.VALIDATION_ERROR.value

    def test_an_image_over_the_policy_limit(self, agent: APIClient, device: Device) -> None:
        from apps.org.services import clone_to_new_version

        stricter = clone_to_new_version(device.policy, max_image_bytes=1024, activate=True)
        device.policy = stricter
        device.save(update_fields=["policy"])

        response = post(agent, image=make_png(1200, 900, colour="red"))

        assert response.status_code == 413
        assert response.json()["code"] == ErrorCode.IMAGE_TOO_LARGE.value

    def test_a_capture_dated_tomorrow(self, agent: APIClient) -> None:
        response = post(agent, captured_at=(timezone.now() + timedelta(days=2)).isoformat())

        assert response.status_code == 400

    def test_an_unconsented_device_is_refused(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Nothing is stored about somebody who has not been shown what is
        collected (specs/constitution.md P1)."""
        unconsented = make_device(
            organization, policy, consented=False, fingerprint="fp-0002", hostname="WS-0002"
        )

        response = post(agent_for(unconsented))

        assert response.status_code == 451
        assert response.json()["code"] == ErrorCode.CONSENT_REQUIRED.value
        assert Screenshot.objects.count() == 0

    def test_a_revoked_device_is_refused(self, device: Device) -> None:
        device.status = DeviceStatus.REVOKED
        device.revoked_at = timezone.now()
        device.save()

        response = post(agent_for(device))

        assert response.status_code == 403
        assert response.json()["code"] == ErrorCode.DEVICE_REVOKED.value

    def test_an_unauthenticated_upload_is_refused(self) -> None:
        response = APIClient().post(reverse("captures:upload"), upload_body(), format="multipart")

        assert response.status_code == 401
        assert Screenshot.objects.count() == 0


class TestAnotherDevicesCaptureIdentifier:
    def test_claiming_it_is_refused(
        self, agent: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """The agent chooses the identifier, so this is the one place it could
        attach a capture to somebody else's history."""
        group_id = str(uuid.uuid4())
        post(agent, group_id=group_id)
        intruder = make_device(organization, policy, fingerprint="fp-0002", hostname="WS-0002")

        response = post(agent_for(intruder), group_id=group_id, display_index=1)

        assert response.status_code == 403
        assert response.json()["code"] == ErrorCode.CROSS_DEVICE_WRITE.value

    def test_the_attempt_is_recorded(
        self, agent: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        group_id = str(uuid.uuid4())
        post(agent, group_id=group_id)
        intruder = make_device(organization, policy, fingerprint="fp-0002", hostname="WS-0002")

        post(agent_for(intruder), group_id=group_id, display_index=1)

        assert AuditEvent.objects.filter(action="security.capture_group_hijack_attempt").exists()


class TestSuppressedCaptures:
    def test_a_suppressed_moment_needs_no_image(self, agent: APIClient) -> None:
        response = agent.post(
            reverse("captures:upload"),
            {
                "group_id": str(uuid.uuid4()),
                "captured_at": timezone.now().isoformat(),
                "reason": CaptureReason.INTERVAL,
                "suppressed": SuppressionReason.BLOCKLIST,
                "foreground_process": "keepass.exe",
            },
            format="multipart",
        )

        assert response.status_code == 201
        assert response.json()["screenshot_id"] is None
        assert CaptureGroup.objects.get().was_suppressed is True
        assert Screenshot.objects.count() == 0

    def test_an_image_and_a_suppression_reason_together_are_refused(self, agent: APIClient) -> None:
        """Otherwise an agent could send a picture while labelling the moment as
        suppressed, which is exactly the claim a reviewer must be able to
        trust."""
        response = post(agent, suppressed=SuppressionReason.BLOCKLIST)

        assert response.status_code == 400

    def test_neither_an_image_nor_a_reason_is_refused(self, agent: APIClient) -> None:
        response = agent.post(
            reverse("captures:upload"),
            {
                "group_id": str(uuid.uuid4()),
                "captured_at": timezone.now().isoformat(),
                "reason": CaptureReason.INTERVAL,
            },
            format="multipart",
        )

        assert response.status_code == 400


class TestRequestValidation:
    @pytest.mark.parametrize(
        "bad",
        [
            {"group_id": "not-a-uuid"},
            {"captured_at": "not-a-date"},
            {"reason": "whenever-it-felt-like-it"},
            {"display_index": -1},
            {"device_timezone": "Mars/Olympus"},
            {"sha256": "short"},
        ],
    )
    def test_a_malformed_request_is_refused(self, agent: APIClient, bad: dict[str, Any]) -> None:
        response = post(agent, **bad)

        assert response.status_code == 400
        assert Screenshot.objects.count() == 0

    def test_no_device_field_is_accepted(self) -> None:
        from apps.captures.serializers import CaptureUploadSerializer

        fields = set(CaptureUploadSerializer().fields)
        assert "device" not in fields
        assert "device_id" not in fields


class TestBodyEncoding:
    """A suppressed capture has no file, so a client sends an ordinary form body.

    Regression test. The endpoint originally accepted multipart only, and the
    Django test client always sends multipart even when no file is attached, so
    every test above passed while a real HTTP client got 415.
    """

    def test_a_form_encoded_suppressed_capture_is_accepted(self, agent: APIClient) -> None:
        response = agent.post(
            reverse("captures:upload"),
            urlencode(
                {
                    "group_id": str(uuid.uuid4()),
                    "captured_at": timezone.now().isoformat(),
                    "reason": CaptureReason.INTERVAL,
                    "suppressed": SuppressionReason.BLOCKLIST,
                    "foreground_process": "keepass.exe",
                }
            ),
            content_type="application/x-www-form-urlencoded",
        )

        assert response.status_code == 201, response.content
        assert CaptureGroup.objects.get().was_suppressed is True

    def test_a_json_body_is_refused(self, agent: APIClient) -> None:
        """One body shape for captures, so the agent and the server cannot
        disagree about how an image is encoded."""
        response = agent.post(
            reverse("captures:upload"),
            {"group_id": str(uuid.uuid4()), "suppressed": SuppressionReason.BLOCKLIST},
            format="json",
        )

        assert response.status_code == 415
