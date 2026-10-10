"""The pages a supervisor reads, and the rule that guards them.

Most of this file is about one thing: a screenshot's bytes may only leave the
server through a view that has already recorded who is being shown them. The
rest — the device list, the day view — is ordinary rendering, tested thinly.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.accounts.services import create_profile
from apps.audit.models import AccessLog, ImageVariant
from apps.captures.models import CaptureReason, SuppressionReason
from apps.captures.services import record_suppressed_capture, store_capture
from apps.devices.models import Device, DeviceStatus
from apps.org.models import CapturePolicy, Organization
from apps.org.services import create_policy

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _isolated_media(settings: Any, tmp_path: Path) -> None:
    """A media directory per test.

    Without this the suite writes screenshots into the development media tree
    and, worse, tests collide on the same content-addressed path: the file is
    named after its digest, so two tests storing the same bytes fight over one
    file. The first run of this file failed exactly that way.
    """
    settings.MEDIA_ROOT = str(tmp_path / "media")


DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

# A real one-pixel WebP. The capture service decodes what it is given to derive
# a thumbnail, so bytes that are not an image would fail for the wrong reason.
ONE_PIXEL_WEBP = bytes.fromhex(
    "524946463c000000574542505650382030000000d001009d012a0100"
    "0100000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000"
)


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme", slug="acme")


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


@pytest.fixture
def supervisor(organization: Organization) -> User:
    user = User.objects.create_user(username="sam", password="correct-horse-battery")
    create_profile(user=user, organization=organization, role=Role.SUPERVISOR)
    return user


@pytest.fixture
def signed_in(client: Client, supervisor: User) -> Client:
    client.force_login(supervisor)
    return client


def a_screenshot(device: Device, payload: bytes = ONE_PIXEL_WEBP) -> Any:
    import uuid

    screenshot, _ = store_capture(
        device,
        image_data=payload,
        declared_sha256=hashlib.sha256(payload).hexdigest(),
        group_id=uuid.uuid4(),
        captured_at=timezone.now(),
        reason=CaptureReason.INTERVAL,
        device_timezone="UTC",
        foreground_process="Code.exe",
        foreground_title="views.py",
        display_index=0,
        display_count=1,
        is_foreground_display=True,
    )
    return screenshot


class TestNothingIsVisibleSignedOut:
    @pytest.mark.parametrize("name", ["review:devices"])
    def test_a_page_redirects_to_the_sign_in(self, client: Client, name: str) -> None:
        response = client.get(reverse(name))

        assert response.status_code == 302
        assert "/login/" in response["Location"]

    def test_a_screenshot_is_not_served(self, client: Client, device: Device) -> None:
        """The whole reason the sign-in exists.

        The server sits on a local network. Without this, anybody who can
        reach the machine could open somebody's screen by typing a URL.
        """
        shot = a_screenshot(device)

        response = client.get(reverse("review:screenshot", args=[shot.pk, "full"]))

        assert response.status_code == 302
        assert AccessLog.objects.count() == 0


class TestServingAScreenshot:
    def test_the_bytes_come_back(self, signed_in: Client, device: Device) -> None:
        shot = a_screenshot(device)

        response = signed_in.get(reverse("review:screenshot", args=[shot.pk, "full"]))

        assert response.status_code == 200
        assert response["Content-Type"] == "image/webp"
        assert b"".join(response.streaming_content)  # type: ignore[attr-defined]

    def test_the_view_is_recorded_with_who_and_when(
        self, signed_in: Client, device: Device, supervisor: User
    ) -> None:
        shot = a_screenshot(device)

        signed_in.get(reverse("review:screenshot", args=[shot.pk, "full"]))

        row = AccessLog.objects.get()
        assert row.screenshot_id == shot.pk
        assert row.device_label == "WS-0001"
        assert supervisor.username in row.actor_label
        assert row.variant == ImageVariant.FULL

    def test_a_thumbnail_and_a_full_view_are_told_apart(
        self, signed_in: Client, device: Device
    ) -> None:
        """A glance while scrolling and a deliberate look are different acts,
        and the log has to be able to answer which one happened."""
        shot = a_screenshot(device)

        signed_in.get(reverse("review:screenshot", args=[shot.pk, "thumb"]))
        signed_in.get(reverse("review:screenshot", args=[shot.pk, "full"]))

        assert set(AccessLog.objects.values_list("variant", flat=True)) == {
            ImageVariant.THUMB,
            ImageVariant.FULL,
        }

    def test_every_served_image_leaves_exactly_one_row(
        self, signed_in: Client, device: Device
    ) -> None:
        """No double counting, and no silent gap."""
        shot = a_screenshot(device)

        for _ in range(3):
            signed_in.get(reverse("review:screenshot", args=[shot.pk, "full"]))

        assert AccessLog.objects.count() == 3

    def test_a_missing_file_is_refused_without_logging_a_view(
        self, signed_in: Client, device: Device
    ) -> None:
        """Nothing was shown, so nothing is recorded as shown.

        The row means "somebody was shown this". Writing one for a 404 would
        put views in the log that never happened, which is a different kind of
        wrong answer from missing one.
        """
        from apps.common.blobstore import get_blob_store

        shot = a_screenshot(device)
        get_blob_store().delete(shot.asset.sha256, "original")
        get_blob_store().delete(shot.asset.sha256, "thumb")

        response = signed_in.get(reverse("review:screenshot", args=[shot.pk, "full"]))

        assert response.status_code == 404
        assert AccessLog.objects.count() == 0


class TestScopeIsEnforced:
    def test_another_organizations_screenshot_is_not_found(
        self, signed_in: Client, policy: CapturePolicy
    ) -> None:
        """A 404, not a 403.

        Telling a stranger that a device exists but is not theirs is already
        telling them something about somebody else's company.
        """
        other_org = Organization.objects.create(name="Other", slug="other")
        other_policy = create_policy(other_org, disclosure_text=DISCLOSURE, activate=True)
        other_device = Device.objects.create(
            organization=other_org,
            policy=other_policy,
            hostname="THEIRS-1",
            machine_fingerprint="fp-theirs",
            status=DeviceStatus.ACTIVE,
        )
        shot = a_screenshot(other_device)

        response = signed_in.get(reverse("review:screenshot", args=[shot.pk, "full"]))

        assert response.status_code == 404
        assert AccessLog.objects.count() == 0

    def test_another_organizations_device_page_is_not_found(self, signed_in: Client) -> None:
        other_org = Organization.objects.create(name="Other", slug="other")
        other_policy = create_policy(other_org, disclosure_text=DISCLOSURE, activate=True)
        other_device = Device.objects.create(
            organization=other_org,
            policy=other_policy,
            hostname="THEIRS-1",
            machine_fingerprint="fp-theirs",
            status=DeviceStatus.ACTIVE,
        )

        assert (
            signed_in.get(reverse("review:device-day", args=[other_device.pk])).status_code == 404
        )

    def test_a_user_with_no_oversee_profile_sees_no_devices(
        self, client: Client, device: Device
    ) -> None:
        """Signed in to Django is not the same as being an Oversee user."""
        stranger = User.objects.create_user(username="nobody", password="x" * 20)
        client.force_login(stranger)

        response = client.get(reverse("review:devices"))

        assert response.status_code == 200
        assert device.hostname not in response.content.decode()


class TestTheDeviceList:
    def test_it_names_the_machines(self, signed_in: Client, device: Device) -> None:
        body = signed_in.get(reverse("review:devices")).content.decode()

        assert device.hostname in body

    def test_it_says_so_when_there_are_none(self, signed_in: Client) -> None:
        body = signed_in.get(reverse("review:devices")).content.decode()

        assert "No machines are enrolled yet" in body


class TestADevicesDay:
    def test_a_screenshot_appears(self, signed_in: Client, device: Device) -> None:
        shot = a_screenshot(device)

        body = signed_in.get(reverse("review:device-day", args=[device.pk])).content.decode()

        assert reverse("review:screenshot", args=[shot.pk, "thumb"]) in body

    def test_a_suppressed_moment_is_shown_rather_than_skipped(
        self, signed_in: Client, device: Device
    ) -> None:
        """A hole in the page reads as a broken agent. It was a rule working.

        This is the page version of why a suppressed capture is stored at all
        (specs/constitution.md P3).
        """
        import uuid

        record_suppressed_capture(
            device,
            group_id=uuid.uuid4(),
            captured_at=timezone.now(),
            reason=CaptureReason.INTERVAL,
            device_timezone="UTC",
            foreground_process="keepass.exe",
            suppressed=SuppressionReason.BLOCKLIST,
            display_count=1,
        )

        body = signed_in.get(reverse("review:device-day", args=[device.pk])).content.decode()

        assert "No picture" in body
        assert "keepass.exe" in body

    def test_an_empty_day_says_nothing_was_recorded(
        self, signed_in: Client, device: Device
    ) -> None:
        """Rather than rendering an empty page, which looks like a bug."""
        yesterday = (timezone.localdate() - timedelta(days=1)).isoformat()

        body = signed_in.get(
            reverse("review:device-day-on", args=[device.pk, yesterday])
        ).content.decode()

        assert "Nothing recorded for this day" in body

    def test_a_nonsense_date_shows_today_rather_than_erroring(
        self, signed_in: Client, device: Device
    ) -> None:
        response = signed_in.get(reverse("review:device-day-on", args=[device.pk, "not-a-date"]))

        assert response.status_code == 200
