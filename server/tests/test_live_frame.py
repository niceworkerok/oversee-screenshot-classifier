"""The live preview stream.

The point of these tests is the separation. A live frame has to reach the
server, replace the previous one, and leave no trace in capture history. If any
one of those stops holding, the cheap stream has quietly become the expensive
one, or a preview has become something a reviewer could mistake for a record.
"""

from __future__ import annotations

import hashlib
import io
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.captures.models import CaptureGroup, ImageAsset, LiveFrame, Screenshot
from apps.captures.serializers import LiveFrameUploadSerializer
from apps.captures.services import (
    LIVE_FRAME_MAX_DIMENSION,
    MAX_LIVE_FRAME_BYTES,
    discard_live_frame,
    store_live_frame,
)
from apps.common.blobstore import InvalidDeviceIdError, get_blob_store
from apps.common.errors import ErrorCode
from apps.devices.auth import issue_device_tokens
from apps.devices.models import Device, DeviceStatus
from apps.devices.services import decommission_device, record_consent, revoke_device
from apps.org.models import CapturePolicy, Organization
from apps.org.services import create_policy

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

pytestmark = pytest.mark.django_db


def make_frame(width: int = 960, height: int = 540, colour: str = "navy") -> bytes:
    """A preview-sized WebP, which is what the agent is asked to send."""
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, format="WEBP", quality=45)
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


def frame_body(image: bytes | None = None, **overrides: Any) -> dict[str, Any]:
    data = make_frame() if image is None else image
    body: dict[str, Any] = {
        "captured_at": timezone.now().isoformat(),
        "sha256": hashlib.sha256(data).hexdigest(),
        "image": SimpleUploadedFile("frame.webp", data, content_type="image/webp"),
    }
    body.update(overrides)
    return body


def put(client: APIClient, **overrides: Any) -> Any:
    return client.put(reverse("captures:live_frame"), frame_body(**overrides), format="multipart")


class TestSendingAFrame:
    def test_a_frame_is_accepted(self, agent: APIClient) -> None:
        response = put(agent)

        assert response.status_code == 200, response.content
        assert LiveFrame.objects.count() == 1

    def test_the_response_describes_the_stored_frame(self, agent: APIClient) -> None:
        response = put(agent)

        body = response.json()
        assert body["width"] == 960
        assert body["height"] == 540
        assert body["byte_size"] > 0
        assert body["received_at"]

    def test_the_bytes_reach_the_store(self, agent: APIClient, device: Device) -> None:
        image = make_frame(colour="olive")

        put(agent, image=image)

        path = get_blob_store().live_frame_path(device.pk)
        assert path.is_file()
        assert path.read_bytes() == image

    def test_the_frame_belongs_to_the_authenticated_device(
        self, agent: APIClient, device: Device
    ) -> None:
        """There is no device field in the request, so this cannot be otherwise."""
        put(agent)

        assert LiveFrame.objects.get().device == device


class TestReplacement:
    def test_a_second_frame_leaves_one_row(self, agent: APIClient) -> None:
        put(agent)
        put(agent, image=make_frame(colour="olive"))

        assert LiveFrame.objects.count() == 1

    def test_a_second_frame_leaves_one_file_holding_the_newer_bytes(
        self, agent: APIClient, device: Device
    ) -> None:
        """Replacement *is* deletion here: both frames write to the same path,
        so there is no previous file left to find."""
        first = make_frame(colour="navy")
        second = make_frame(colour="olive")

        put(agent, image=first)
        put(agent, image=second)

        live_root = get_blob_store().live_frame_path(device.pk).parent
        files = sorted(live_root.iterdir())
        assert len(files) == 1
        assert files[0].read_bytes() == second
        assert files[0].read_bytes() != first

    def test_the_row_records_the_newer_frame(self, agent: APIClient) -> None:
        earlier = timezone.now() - timedelta(minutes=5)

        put(agent, captured_at=earlier.isoformat())
        put(agent, image=make_frame(640, 360, colour="olive"))

        frame = LiveFrame.objects.get()
        assert frame.width == 640
        assert frame.captured_at > earlier

    def test_two_devices_keep_separate_frames(
        self, agent: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        other = make_device(organization, policy, fingerprint="fp-0002", hostname="WS-0002")

        put(agent)
        put(agent_for(other))

        assert LiveFrame.objects.count() == 2
        live_root = get_blob_store().live_frame_path(other.pk).parent
        assert len(sorted(live_root.iterdir())) == 2


class TestSeparationFromHistory:
    def test_a_frame_creates_no_capture_history(self, agent: APIClient) -> None:
        """Nothing that reads the timeline can reach a live frame, so a preview
        can never be shown as a record of what happened."""
        put(agent)

        assert CaptureGroup.objects.count() == 0
        assert Screenshot.objects.count() == 0

    def test_a_frame_creates_no_image_asset(self, agent: APIClient) -> None:
        """A live frame is addressed by device, not by digest. An asset row
        would give retention and deduplication a claim on it."""
        put(agent)

        assert ImageAsset.objects.count() == 0

    def test_a_frame_is_not_a_capture(self, agent: APIClient, device: Device) -> None:
        """A device sending previews while its captures fail is a fault a
        supervisor has to be able to see."""
        put(agent)

        device.refresh_from_db()
        assert device.last_capture_at is None

    def test_a_frame_is_outside_the_content_addressed_tree(
        self, agent: APIClient, device: Device
    ) -> None:
        store = get_blob_store()

        put(agent)

        assert not (store.live_frame_path(device.pk).parent.parent / "blobs").exists()
        assert store.live_frame_path(device.pk).is_file()


class TestRefusals:
    def test_a_wrong_digest(self, agent: APIClient) -> None:
        response = put(agent, sha256="0" * 64)

        assert response.status_code == 409
        assert response.json()["code"] == ErrorCode.DIGEST_MISMATCH.value
        assert LiveFrame.objects.count() == 0

    def test_a_frame_too_large_for_the_preview_stream(self, agent: APIClient) -> None:
        """A full screenshot must not get in through the preview door, or the
        cheap stream quietly becomes the expensive one."""
        oversized = b"\x00" * (MAX_LIVE_FRAME_BYTES + 1)

        response = put(agent, image=oversized, sha256=hashlib.sha256(oversized).hexdigest())

        assert response.status_code == 413
        assert response.json()["code"] == ErrorCode.IMAGE_TOO_LARGE.value

    def test_a_frame_with_full_screen_dimensions(self, agent: APIClient) -> None:
        wide = make_frame(LIVE_FRAME_MAX_DIMENSION + 1, 200)

        response = put(agent, image=wide, sha256=hashlib.sha256(wide).hexdigest())

        assert response.status_code == 400
        assert LiveFrame.objects.count() == 0

    def test_a_file_that_is_not_an_image(self, agent: APIClient) -> None:
        junk = b"this is not an image at all"

        response = put(agent, image=junk, sha256=hashlib.sha256(junk).hexdigest())

        assert response.status_code == 400

    def test_a_frame_dated_tomorrow(self, agent: APIClient) -> None:
        response = put(agent, captured_at=(timezone.now() + timedelta(days=2)).isoformat())

        assert response.status_code == 400

    def test_a_frame_with_no_image(self, agent: APIClient) -> None:
        response = agent.put(
            reverse("captures:live_frame"),
            {"captured_at": timezone.now().isoformat(), "sha256": "0" * 64},
            format="multipart",
        )

        assert response.status_code == 400

    def test_an_unconsented_device_is_refused(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """A preview is still a picture of somebody's screen."""
        unconsented = make_device(
            organization, policy, consented=False, fingerprint="fp-0002", hostname="WS-0002"
        )

        response = put(agent_for(unconsented))

        assert response.status_code == 451
        assert response.json()["code"] == ErrorCode.CONSENT_REQUIRED.value
        assert LiveFrame.objects.count() == 0

    def test_a_revoked_device_is_refused(self, device: Device) -> None:
        device.status = DeviceStatus.REVOKED
        device.revoked_at = timezone.now()
        device.save()

        response = put(agent_for(device))

        assert response.status_code == 403
        assert response.json()["code"] == ErrorCode.DEVICE_REVOKED.value

    def test_an_unauthenticated_frame_is_refused(self) -> None:
        response = APIClient().put(reverse("captures:live_frame"), frame_body(), format="multipart")

        assert response.status_code == 401
        assert LiveFrame.objects.count() == 0

    def test_posting_instead_of_putting_is_refused(self, agent: APIClient) -> None:
        """PUT, because there is one frame per device and sending another
        replaces it."""
        response = agent.post(reverse("captures:live_frame"), frame_body(), format="multipart")

        assert response.status_code == 405

    def test_no_device_field_is_accepted(self) -> None:
        fields = set(LiveFrameUploadSerializer().fields)

        assert "device" not in fields
        assert "device_id" not in fields


class TestDiscardingAFrame:
    """A withdrawn device must not leave a picture of its screen behind.

    Retained captures survive revocation because they cover a period when
    monitoring was authorised. A live frame does not: it was never retained and
    was only ever meant to be current.
    """

    def test_revoking_a_device_removes_its_frame(
        self, agent: APIClient, device: Device, django_capture_on_commit_callbacks: Any
    ) -> None:
        put(agent)
        path = get_blob_store().live_frame_path(device.pk)
        assert path.is_file()

        with django_capture_on_commit_callbacks(execute=True):
            revoke_device(device)

        assert LiveFrame.objects.count() == 0
        assert not path.exists()

    def test_decommissioning_a_device_removes_its_frame(
        self, agent: APIClient, device: Device, django_capture_on_commit_callbacks: Any
    ) -> None:
        put(agent)
        path = get_blob_store().live_frame_path(device.pk)

        with django_capture_on_commit_callbacks(execute=True):
            decommission_device(device)

        assert LiveFrame.objects.count() == 0
        assert not path.exists()

    def test_revoking_leaves_the_other_devices_frame_alone(
        self,
        agent: APIClient,
        device: Device,
        organization: Organization,
        policy: CapturePolicy,
        django_capture_on_commit_callbacks: Any,
    ) -> None:
        other = make_device(organization, policy, fingerprint="fp-0002", hostname="WS-0002")
        put(agent)
        put(agent_for(other))

        with django_capture_on_commit_callbacks(execute=True):
            revoke_device(device)

        assert LiveFrame.objects.get().device == other
        assert get_blob_store().live_frame_path(other.pk).is_file()

    def test_the_removal_is_recorded(
        self, agent: APIClient, device: Device, django_capture_on_commit_callbacks: Any
    ) -> None:
        """An auditor reading a revocation should see that the preview went."""
        put(agent)

        with django_capture_on_commit_callbacks(execute=True):
            revoke_device(device)

        event = AuditEvent.objects.filter(action="device.revoked").latest("occurred_at")
        assert event.detail["live_frame_discarded"] is True

    def test_discarding_a_device_with_no_frame_is_harmless(self, device: Device) -> None:
        assert discard_live_frame(device) is False


class TestTheServiceDirectly:
    def test_storing_a_frame_returns_the_row(self, device: Device) -> None:
        image = make_frame()

        frame = store_live_frame(
            device,
            image_data=image,
            declared_sha256=hashlib.sha256(image).hexdigest(),
            captured_at=timezone.now(),
        )

        assert frame.device == device
        assert frame.byte_size == len(image)

    def test_a_fresh_frame_is_not_stale(self, device: Device) -> None:
        image = make_frame()

        frame = store_live_frame(
            device,
            image_data=image,
            declared_sha256=hashlib.sha256(image).hexdigest(),
            captured_at=timezone.now(),
        )

        assert frame.is_stale() is False

    def test_a_frame_path_cannot_be_built_from_a_bad_device_id(self) -> None:
        """The device id ends up in a path, so it is parsed rather than
        trusted."""
        with pytest.raises(InvalidDeviceIdError):
            get_blob_store().live_frame_path("../../etc/passwd")

    def test_an_unknown_device_id_is_still_a_valid_path(self) -> None:
        """A UUID that names nothing is not a path problem."""
        path = get_blob_store().live_frame_path(uuid.uuid4())

        assert path.name.endswith(".webp")
