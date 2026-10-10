"""Captures, screenshots, shared image assets and live frames.

The distinctions get the attention here: that a suppressed moment is still a
row rather than a hole, that an asset shared by two screenshots cannot vanish
under either, and that a live frame can never be mistaken for history.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import timedelta

import pytest
from django.db.models import ProtectedError
from django.db.utils import IntegrityError
from django.utils import timezone

from apps.captures.models import (
    SUSPICIOUS_CLOCK_SKEW,
    CaptureGroup,
    CaptureReason,
    ImageAsset,
    LiveFrame,
    Screenshot,
    SuppressionReason,
)
from apps.devices.models import Device, DeviceStatus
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


@pytest.fixture
def device(organization: Organization, policy: CapturePolicy) -> Device:
    return Device.objects.create(
        organization=organization,
        policy=policy,
        hostname="WS-0001",
        machine_fingerprint="fp-0001",
        status=DeviceStatus.ACTIVE,
        device_timezone="Europe/London",
    )


def make_asset(payload: bytes = b"image-bytes", **overrides: object) -> ImageAsset:
    defaults: dict[str, object] = {
        "sha256": hashlib.sha256(payload).hexdigest(),
        "byte_size": len(payload),
        "width": 1920,
        "height": 1080,
    }
    defaults.update(overrides)
    return ImageAsset.objects.create(**defaults)


def make_group(device: Device, **overrides: object) -> CaptureGroup:
    defaults: dict[str, object] = {
        "device": device,
        "captured_at": timezone.now(),
        "device_timezone": device.device_timezone,
        "reason": CaptureReason.INTERVAL,
    }
    defaults.update(overrides)
    return CaptureGroup.objects.create(**defaults)


def make_screenshot(group: CaptureGroup, asset: ImageAsset, **overrides: object) -> Screenshot:
    defaults: dict[str, object] = {
        "group": group,
        "device": group.device,
        "captured_at": group.captured_at,
        "asset": asset,
        "display_index": 0,
    }
    defaults.update(overrides)
    return Screenshot.objects.create(**defaults)


class TestImageAsset:
    def test_the_digest_is_the_identity(self) -> None:
        asset = make_asset()

        assert asset.pk == asset.sha256
        assert len(asset.sha256) == 64

    def test_identical_images_cannot_be_stored_twice(self) -> None:
        """Content addressing is what collapses an hour of an unchanging editor
        window into one row."""
        make_asset(b"same")

        with pytest.raises(IntegrityError):
            make_asset(b"same")

    def test_the_reference_count_starts_at_zero(self) -> None:
        assert make_asset().reference_count == 0

    def test_there_is_no_stored_path(self) -> None:
        """Derived from the digest by the blob store, so there is no second copy
        of the location to fall out of step with the file."""
        field_names = {field.name for field in ImageAsset._meta.fields}

        assert not {"rel_path", "path", "file"} & field_names


class TestCaptureGroup:
    def test_the_agent_supplies_the_identifier(self, device: Device) -> None:
        """A capture is named before the server has seen it, which is what
        makes a retried upload converge on one row."""
        chosen = uuid.UUID("018f0000-0000-7000-8000-000000000001")

        group = make_group(device, id=chosen)

        assert group.pk == chosen

    def test_the_same_identifier_cannot_be_used_twice(self, device: Device) -> None:
        chosen = uuid.uuid4()
        make_group(device, id=chosen)

        with pytest.raises(IntegrityError):
            make_group(device, id=chosen)

    def test_captured_and_received_times_are_kept_apart(self, device: Device) -> None:
        """So a wrong agent clock is visible rather than silently believed."""
        claimed = timezone.now() - timedelta(minutes=30)

        group = make_group(device, captured_at=claimed)

        assert group.captured_at == claimed
        assert group.received_at > claimed

    def test_a_small_clock_difference_is_not_flagged(self, device: Device) -> None:
        group = make_group(device, captured_at=timezone.now() - timedelta(seconds=2))

        assert group.has_suspicious_clock is False

    def test_a_large_clock_difference_is_flagged(self, device: Device) -> None:
        """A reviewer reading a time needs to know when not to trust it."""
        group = make_group(
            device, captured_at=timezone.now() - SUSPICIOUS_CLOCK_SKEW - timedelta(minutes=1)
        )

        assert group.has_suspicious_clock is True

    def test_the_device_timezone_is_stored_on_the_capture(self, device: Device) -> None:
        """A laptop that travels changes zone, and a capture must still render
        in the local time it was actually taken in."""
        group = make_group(device, device_timezone="Asia/Seoul")

        assert group.device_timezone == "Asia/Seoul"

    def test_local_time_is_rendered_in_the_recorded_zone(self, device: Device) -> None:
        from datetime import UTC, datetime

        noon_utc = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

        group = make_group(device, captured_at=noon_utc, device_timezone="Asia/Seoul")

        assert group.local_captured_at() == "2026-06-01 21:00:00"

    def test_an_unknown_zone_falls_back_rather_than_breaking_the_timeline(
        self, device: Device
    ) -> None:
        group = make_group(device, device_timezone="Mars/Olympus")

        assert group.local_captured_at()


class TestSuppressedCaptures:
    def test_an_ordinary_capture_is_not_suppressed(self, device: Device) -> None:
        assert make_group(device).was_suppressed is False

    @pytest.mark.parametrize("reason", list(SuppressionReason))
    def test_a_suppressed_moment_is_still_a_row(
        self, device: Device, reason: SuppressionReason
    ) -> None:
        """The alternative is a silent hole, and a reviewer cannot tell a hole
        caused by a privacy rule from one caused by a broken agent
        (specs/constitution.md P3)."""
        group = make_group(device, suppressed=reason)

        assert group.was_suppressed is True
        assert group.suppressed == reason

    def test_a_suppressed_group_needs_no_screenshot(self, device: Device) -> None:
        group = make_group(device, suppressed=SuppressionReason.BLOCKLIST)

        assert group.screenshots.count() == 0


class TestScreenshot:
    def test_a_screenshot_belongs_to_a_group_and_a_display(self, device: Device) -> None:
        group = make_group(device)

        shot = make_screenshot(group, make_asset())

        assert shot.group == group
        assert shot.display_index == 0

    def test_two_displays_make_two_screenshots_in_one_group(self, device: Device) -> None:
        """Which is what lets a reviewer see both halves of what the person was
        actually looking at."""
        group = make_group(device, display_count=2)

        make_screenshot(group, make_asset(b"left"), display_index=0)
        make_screenshot(group, make_asset(b"right"), display_index=1)

        assert group.screenshots.count() == 2

    def test_a_display_cannot_appear_twice_in_one_group(self, device: Device) -> None:
        group = make_group(device)
        make_screenshot(group, make_asset(b"first"), display_index=0)

        with pytest.raises(IntegrityError):
            make_screenshot(group, make_asset(b"second"), display_index=0)

    def test_an_asset_cannot_be_deleted_from_under_a_screenshot(self, device: Device) -> None:
        """Retention deletes screenshots first and only then unlinks assets
        nothing points at."""
        asset = make_asset()
        make_screenshot(make_group(device), asset)

        with pytest.raises(ProtectedError):
            asset.delete()

    def test_one_asset_can_back_several_screenshots(self, device: Device) -> None:
        asset = make_asset()
        make_screenshot(make_group(device), asset, display_index=0)
        make_screenshot(make_group(device), asset, display_index=0)

        assert asset.screenshots.count() == 2

    def test_deleting_a_group_removes_its_screenshots(self, device: Device) -> None:
        group = make_group(device)
        make_screenshot(group, make_asset())

        group.delete()

        assert Screenshot.objects.count() == 0

    def test_device_and_time_are_carried_on_the_screenshot(self, device: Device) -> None:
        """Denormalised from the group, so a reviewer's day is one index scan
        rather than a join on every page."""
        group = make_group(device)

        shot = make_screenshot(group, make_asset())

        assert shot.device == device
        assert shot.captured_at == group.captured_at


# The live frame's own tests live in test_live_frame.py, which drives the real
# endpoint and covers the same ground this file used to repeat at the model
# level: one row per device, a second frame replacing the first, removal on
# revocation, and a path that cannot be built from a bad device id. Eleven
# duplicated cases were removed rather than kept in two places, where the two
# can disagree and the reader cannot tell which is authoritative.
#
# One case was not covered there and is kept below, because the whole point of
# the live stream is that a frame stops being worth showing.


class TestLiveFrameStaleness:
    def test_an_old_frame_is_stale(self, device: Device) -> None:
        """A preview nobody has refreshed is not "what is on screen now".

        The live wall has to say a device went quiet rather than keep showing
        the last thing it saw, which would be a picture presented as current
        that is nothing of the kind.
        """
        # Measured from received_at, not captured_at. An agent whose clock is
        # wrong must not be able to make a frame look fresh.
        frame = LiveFrame.objects.create(
            device=device,
            captured_at=timezone.now() - timedelta(minutes=10),
            received_at=timezone.now() - timedelta(minutes=10),
            byte_size=1024,
            width=960,
            height=540,
        )

        assert frame.is_stale()
