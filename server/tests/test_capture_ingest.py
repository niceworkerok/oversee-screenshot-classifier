"""Accepting a screenshot: verification, validation and storage.

The refusals carry the weight. What arrives is an untrusted file from a
workstation, so the tests push on a wrong digest, a file that is not an image,
one that is too large, one claiming an impossible time, and an identifier
belonging to somebody else's device.
"""

from __future__ import annotations

import hashlib
import io
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from django.utils import timezone
from PIL import Image

from apps.captures.models import (
    CaptureGroup,
    CaptureReason,
    ImageAsset,
    Screenshot,
    SuppressionReason,
)
from apps.captures.services import (
    DigestMismatchError,
    GroupBelongsToAnotherDeviceError,
    ImageTooLargeError,
    TimestampFromTheFutureError,
    UnsupportedImageError,
    derive_thumbnail,
    inspect_image,
    record_suppressed_capture,
    store_capture,
    verify_digest,
)
from apps.common.blobstore import get_blob_store
from apps.devices.models import Device, DeviceStatus
from apps.org.models import CapturePolicy, Organization
from apps.org.services import create_policy

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

pytestmark = pytest.mark.django_db


def make_png(width: int = 400, height: int = 300, colour: str = "navy") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, format="PNG")
    return buffer.getvalue()


def make_noisy_png(width: int = 200, height: int = 200) -> bytes:
    """An image that does not compress away, for size-limit tests."""
    import os

    buffer = io.BytesIO()
    Image.frombytes("RGB", (width, height), os.urandom(width * height * 3)).save(
        buffer, format="PNG"
    )
    return buffer.getvalue()


def make_webp(width: int = 400, height: int = 300) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "teal").save(buffer, format="WEBP")
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def _isolated_media(settings: object, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = str(tmp_path / "media")  # type: ignore[attr-defined]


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
        status=DeviceStatus.ACTIVE,
    )


def upload(
    device: Device, image: bytes | None = None, **overrides: object
) -> tuple[Screenshot, bool]:
    data = image if image is not None else make_png()
    kwargs: dict[str, object] = {
        "group_id": uuid.uuid4(),
        "captured_at": timezone.now(),
        "reason": CaptureReason.INTERVAL,
        "display_index": 0,
        "image_data": data,
        "declared_sha256": hashlib.sha256(data).hexdigest(),
        "foreground_process": "Code.exe",
        "foreground_title": "services.py - oversee",
    }
    kwargs.update(overrides)
    return store_capture(device, **kwargs)  # type: ignore[arg-type]


class TestDigestVerification:
    def test_matching_bytes_pass(self) -> None:
        data = make_png()

        assert verify_digest(data, hashlib.sha256(data).hexdigest())

    def test_the_digest_is_checked_before_anything_decodes_the_bytes(self, device: Device) -> None:
        """A truncated or tampered upload is refused rather than parsed."""
        with pytest.raises(DigestMismatchError):
            upload(device, declared_sha256="0" * 64)

    def test_a_truncated_upload_is_refused(self, device: Device) -> None:
        data = make_png()
        truncated = data[: len(data) // 2]

        with pytest.raises(DigestMismatchError):
            upload(device, image=truncated, declared_sha256=hashlib.sha256(data).hexdigest())

    def test_a_refused_digest_stores_nothing(self, device: Device) -> None:
        with pytest.raises(DigestMismatchError):
            upload(device, declared_sha256="0" * 64)

        assert Screenshot.objects.count() == 0
        assert ImageAsset.objects.count() == 0


class TestImageValidation:
    @pytest.mark.parametrize("payload", [make_png(), make_webp()])
    def test_accepted_formats_pass(self, payload: bytes) -> None:
        facts = inspect_image(payload, max_bytes=1_000_000)

        assert facts.width == 400
        assert facts.height == 300

    def test_a_file_that_is_not_an_image_is_refused(self) -> None:
        with pytest.raises(UnsupportedImageError):
            inspect_image(b"this is just text", max_bytes=1_000_000)

    def test_an_empty_file_is_refused(self) -> None:
        with pytest.raises(UnsupportedImageError):
            inspect_image(b"", max_bytes=1_000_000)

    def test_an_oversized_image_is_refused_before_decoding(self) -> None:
        """The cheapest way to refuse an enormous upload is to not parse it."""
        with pytest.raises(ImageTooLargeError):
            inspect_image(make_png(), max_bytes=10)

    def test_the_policy_sets_the_limit(self, device: Device) -> None:
        """Lowered by cloning to a new version, because a version a device is
        already using cannot be edited in place."""
        from apps.org.services import clone_to_new_version

        stricter = clone_to_new_version(device.policy, max_image_bytes=1024, activate=True)
        device.policy = stricter
        device.save(update_fields=["policy"])

        # Noise rather than a solid colour: a flat image compresses to well
        # under a kilobyte and would pass the limit being tested.
        noisy = make_noisy_png()
        assert len(noisy) > 1024

        with pytest.raises(ImageTooLargeError):
            upload(device, image=noisy)

    def test_a_gif_is_refused(self) -> None:
        buffer = io.BytesIO()
        Image.new("RGB", (10, 10), "red").save(buffer, format="GIF")

        with pytest.raises(UnsupportedImageError):
            inspect_image(buffer.getvalue(), max_bytes=1_000_000)


class TestThumbnails:
    def test_a_thumbnail_is_produced(self) -> None:
        thumbnail = derive_thumbnail(make_png(1920, 1080))

        with Image.open(io.BytesIO(thumbnail)) as image:
            assert max(image.size) <= 320
            assert image.format == "WEBP"

    def test_the_aspect_ratio_is_kept(self) -> None:
        thumbnail = derive_thumbnail(make_png(1600, 400))

        with Image.open(io.BytesIO(thumbnail)) as image:
            assert image.size == (320, 80)

    def test_the_thumbnail_is_produced_here_not_trusted(self, device: Device) -> None:
        """Otherwise a reviewer scrolling a day would be looking at images this
        server never inspected."""
        upload(device)

        asset = ImageAsset.objects.get()
        assert asset.has_thumbnail is True
        assert get_blob_store().exists(asset.sha256, "thumb")


class TestTimestamps:
    def test_a_normal_capture_time_is_accepted(self, device: Device) -> None:
        _, created = upload(device, captured_at=timezone.now() - timedelta(minutes=5))

        assert created is True

    def test_a_small_clock_drift_is_accepted(self, device: Device) -> None:
        """Workstation clocks drift. The difference is recorded, not refused."""
        _, created = upload(device, captured_at=timezone.now() + timedelta(minutes=2))

        assert created is True

    def test_a_capture_from_tomorrow_is_refused(self, device: Device) -> None:
        """Accepting it would place a capture in a part of the timeline that
        has not happened."""
        with pytest.raises(TimestampFromTheFutureError):
            upload(device, captured_at=timezone.now() + timedelta(days=2))


class TestStoring:
    def test_a_screenshot_and_its_group_are_created(self, device: Device) -> None:
        screenshot, created = upload(device)

        assert created is True
        assert Screenshot.objects.count() == 1
        assert CaptureGroup.objects.count() == 1
        assert screenshot.group.foreground_process == "Code.exe"

    def test_the_bytes_land_where_the_asset_says(self, device: Device) -> None:
        screenshot, _ = upload(device)

        store = get_blob_store()
        assert store.exists(screenshot.asset.sha256, "original")
        assert store.size_of(screenshot.asset.sha256) == screenshot.asset.byte_size

    def test_the_device_s_last_capture_time_is_updated(self, device: Device) -> None:
        assert device.last_capture_at is None

        upload(device)

        device.refresh_from_db()
        assert device.last_capture_at is not None

    def test_two_displays_share_one_group(self, device: Device) -> None:
        """A multi-monitor capture arrives as several requests sharing one
        identifier."""
        group_id = uuid.uuid4()

        upload(device, group_id=group_id, display_index=0, image=make_png(colour="navy"))
        upload(device, group_id=group_id, display_index=1, image=make_png(colour="olive"))

        assert CaptureGroup.objects.count() == 1
        assert Screenshot.objects.filter(group_id=group_id).count() == 2

    def test_identical_images_share_one_asset(self, device: Device) -> None:
        """An hour of an unchanging editor window collapses to one file."""
        same = make_png()

        upload(device, image=same)
        upload(device, image=same)

        assert Screenshot.objects.count() == 2
        assert ImageAsset.objects.count() == 1

    def test_a_shared_asset_counts_its_references(self, device: Device) -> None:
        """Retention unlinks the file at zero, so an image two captures share
        must not be removed when only one expires."""
        same = make_png()

        upload(device, image=same)
        upload(device, image=same)

        assert ImageAsset.objects.get().reference_count == 2


class TestRetrying:
    def test_the_same_capture_twice_creates_one_row(self, device: Device) -> None:
        """What lets an agent retry an upload whose response it never saw."""
        group_id = uuid.uuid4()
        image = make_png()

        first, created_first = upload(device, group_id=group_id, image=image)
        second, created_second = upload(device, group_id=group_id, image=image)

        assert created_first is True
        assert created_second is False
        assert first.pk == second.pk
        assert Screenshot.objects.count() == 1

    def test_a_retry_does_not_double_the_reference_count(self, device: Device) -> None:
        group_id = uuid.uuid4()
        image = make_png()

        upload(device, group_id=group_id, image=image)
        upload(device, group_id=group_id, image=image)

        assert ImageAsset.objects.get().reference_count == 1


class TestAnotherDevicesIdentifier:
    def test_claiming_a_group_belonging_to_another_device_is_refused(
        self, organization: Organization, policy: CapturePolicy, device: Device
    ) -> None:
        """The agent chooses this identifier, so this is the one place a device
        could try to attach a capture to somebody else's history."""
        other = Device.objects.create(
            organization=organization,
            policy=policy,
            hostname="WS-0002",
            machine_fingerprint="fp-0002",
            status=DeviceStatus.ACTIVE,
        )
        group_id = uuid.uuid4()
        upload(device, group_id=group_id)

        with pytest.raises(GroupBelongsToAnotherDeviceError):
            upload(other, group_id=group_id, display_index=1)

    def test_the_other_device_s_capture_is_untouched(
        self, organization: Organization, policy: CapturePolicy, device: Device
    ) -> None:
        other = Device.objects.create(
            organization=organization,
            policy=policy,
            hostname="WS-0002",
            machine_fingerprint="fp-0002",
            status=DeviceStatus.ACTIVE,
        )
        group_id = uuid.uuid4()
        upload(device, group_id=group_id)

        with pytest.raises(GroupBelongsToAnotherDeviceError):
            upload(other, group_id=group_id, display_index=1)

        assert Screenshot.objects.filter(device=other).count() == 0
        assert CaptureGroup.objects.get(pk=group_id).device == device


class TestSuppressedCaptures:
    def test_a_suppressed_moment_is_recorded_without_an_image(self, device: Device) -> None:
        """Without it the timeline shows a hole, and a reviewer cannot tell a
        hole caused by a privacy rule from a broken agent
        (specs/constitution.md P3)."""
        group, created = record_suppressed_capture(
            device,
            group_id=uuid.uuid4(),
            captured_at=timezone.now(),
            reason=CaptureReason.INTERVAL,
            suppressed=SuppressionReason.BLOCKLIST,
        )

        assert created is True
        assert group.was_suppressed is True
        assert Screenshot.objects.count() == 0

    @pytest.mark.parametrize("suppressed", list(SuppressionReason))
    def test_every_suppression_reason_can_be_recorded(
        self, device: Device, suppressed: SuppressionReason
    ) -> None:
        group, _ = record_suppressed_capture(
            device,
            group_id=uuid.uuid4(),
            captured_at=timezone.now(),
            reason=CaptureReason.INTERVAL,
            suppressed=suppressed,
        )

        assert group.suppressed == suppressed

    def test_no_window_title_is_stored(self, device: Device) -> None:
        """The point of a blocklist rule is that this window is private, and
        the title is often the most revealing part of it."""
        group, _ = record_suppressed_capture(
            device,
            group_id=uuid.uuid4(),
            captured_at=timezone.now(),
            reason=CaptureReason.INTERVAL,
            suppressed=SuppressionReason.BLOCKLIST,
            foreground_process="keepass.exe",
        )

        assert group.foreground_title == ""
        assert group.foreground_process == "keepass.exe"

    def test_recording_it_twice_creates_one_row(self, device: Device) -> None:
        group_id = uuid.uuid4()
        common: dict[str, object] = {
            "group_id": group_id,
            "captured_at": timezone.now(),
            "reason": CaptureReason.INTERVAL,
            "suppressed": SuppressionReason.PAUSED,
        }

        _, first = record_suppressed_capture(device, **common)  # type: ignore[arg-type]
        _, second = record_suppressed_capture(device, **common)  # type: ignore[arg-type]

        assert first is True
        assert second is False
        assert CaptureGroup.objects.count() == 1
