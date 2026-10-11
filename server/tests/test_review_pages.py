"""The pages a supervisor reads, and the rule that guards them.

Most of this file is about one thing: a screenshot's bytes may only leave the
server through a view that has already recorded who is being shown them. The
rest — the device list, the day view — is ordinary rendering, tested thinly.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.accounts.services import create_profile
from apps.activity.models import (
    ActivityInterval,
    Category,
    CategoryRule,
    IntervalKind,
    MatchField,
)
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


class TestTheRoot:
    def test_it_opens_the_review_pages(self, signed_in: Client) -> None:
        """The product, as far as a supervisor is concerned, is these pages.
        A 404 at the root would be a bad first thing to see."""
        response = signed_in.get("/")

        assert response.status_code == 302
        assert response.headers["Location"] == reverse("review:devices")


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


YESTERDAY = timezone.localdate() - timedelta(days=1)


def yesterdays_page(client: Client, device: Device) -> str:
    url = reverse("review:device-day-on", args=[device.pk, YESTERDAY.isoformat()])
    return client.get(url).content.decode()


def an_interval(
    device: Device,
    *,
    kind: str = IntervalKind.FOREGROUND,
    process: str = "Code.exe",
    minutes: int = 10,
    at_hour: int = 9,
) -> ActivityInterval:
    """One interval at nine in the morning, yesterday.

    Yesterday, deliberately. The summary counts today only as far as now, so
    an interval placed at nine on a page fetched at two in the morning sits in
    the future and is correctly ignored — which is how these tests first
    failed. A day that is over has no such edge.
    """
    import uuid

    start = timezone.make_aware(
        datetime.combine(YESTERDAY, time.min), timezone.get_current_timezone()
    ) + timedelta(hours=at_hour)
    return ActivityInterval.objects.create(
        client_interval_id=uuid.uuid4(),
        device=device,
        kind=kind,
        started_at=start,
        ended_at=start + timedelta(minutes=minutes),
        foreground_process=process,
    )


class TestTheCharts:
    """What a device's day looks like on the page: captures per hour, the
    timeline strip, and the summary. The arithmetic behind the summary is
    tested in test_day_summary.py; this is about what reaches the HTML."""

    def test_the_day_always_has_twenty_four_bars(self, signed_in: Client, device: Device) -> None:
        """Including the empty hours. Showing only the hours with data would
        make a machine that was off all morning look like one that worked a
        short day."""
        a_screenshot(device)

        body = signed_in.get(reverse("review:device-day", args=[device.pk])).content.decode()

        assert body.count('class="hour"') == 24

    def test_the_busiest_hour_is_the_tallest_bar(self, device: Device) -> None:
        from apps.review.views import _captures_by_hour

        now = timezone.localtime(timezone.now()).replace(hour=14, minute=0)
        groups = [
            type("G", (), {"captured_at": now})(),
            type("G", (), {"captured_at": now})(),
            type("G", (), {"captured_at": now.replace(hour=15)})(),
        ]

        bars = _captures_by_hour(groups)

        assert bars[14] == {"hour": 14, "count": 2, "height": 100}
        assert bars[15] == {"hour": 15, "count": 1, "height": 50}
        assert bars[0] == {"hour": 0, "count": 0, "height": 0}

    def test_a_category_appears_with_the_rule_that_claimed_the_time(
        self, signed_in: Client, device: Device, organization: Organization
    ) -> None:
        """A number nobody can trace back to a reason is not something a
        supervisor should be acting on."""
        made = Category.objects.create(organization=organization, name="Development")
        CategoryRule.objects.create(category=made, field=MatchField.PROCESS, pattern="Code.exe")
        an_interval(device, process="Code.exe", minutes=30)

        body = yesterdays_page(signed_in, device)

        assert "Development" in body
        assert "application matches Code.exe" in body
        assert "30m" in body

    def test_unattended_time_is_named_rather_than_dropped(
        self, signed_in: Client, device: Device
    ) -> None:
        """A total that quietly excluded the time nobody was typing would be a
        more flattering number and a less true one."""
        an_interval(device, kind=IntervalKind.IDLE, process="", minutes=15)
        an_interval(device, kind=IntervalKind.LOCKED, process="", minutes=25, at_hour=12)

        body = yesterdays_page(signed_in, device)

        assert "Present but no input" in body
        assert "Session locked" in body

    def test_time_no_rule_claimed_is_shown_as_uncategorised(
        self, signed_in: Client, device: Device
    ) -> None:
        """Never folded into a category, and never left out."""
        an_interval(device, process="mystery.exe", minutes=20)

        body = yesterdays_page(signed_in, device)

        assert "Uncategorised" in body
        assert "No categories exist yet" in body

    def test_a_day_with_no_intervals_is_all_no_data(
        self, signed_in: Client, device: Device
    ) -> None:
        """Rather than an empty panel, which reads as a broken page instead of
        as a machine that was not running."""
        a_screenshot(device)

        body = signed_in.get(reverse("review:device-day", args=[device.pk])).content.decode()

        assert "No data" in body
        assert "all of it accounted for" in body

    def test_the_timeline_strip_is_drawn(self, signed_in: Client, device: Device) -> None:
        an_interval(device, process="Code.exe", minutes=30)

        body = yesterdays_page(signed_in, device)

        assert 'class="strip"' in body
        assert 'class="seg"' in body
