"""The wall of what is on screen now.

Two rules carry this file. A frame the server will not call current must not
reach the page as a picture, because somebody glancing at a wall reads
pictures and not captions. And watching somebody's screen is logged, like
every other way of looking at one — the only difference is that a stare is
recorded by the minute rather than by the frame.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.accounts.services import create_profile
from apps.audit.models import AccessLog, AccessTarget, ImageVariant
from apps.captures.models import LiveFrame
from apps.captures.services import store_live_frame
from apps.devices.models import Device, DeviceStatus
from apps.org.models import CapturePolicy, Organization
from apps.org.services import create_policy

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _isolated_media(settings: Any, tmp_path: Path) -> None:
    settings.MEDIA_ROOT = str(tmp_path / "media")


DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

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


def a_frame(device: Device) -> LiveFrame:
    return store_live_frame(
        device,
        image_data=ONE_PIXEL_WEBP,
        declared_sha256=hashlib.sha256(ONE_PIXEL_WEBP).hexdigest(),
        captured_at=timezone.now(),
    )


def age(frame: LiveFrame, seconds: int) -> None:
    """Push a frame into the past without waiting for it to get there."""
    LiveFrame.objects.filter(pk=frame.pk).update(
        received_at=timezone.now() - timedelta(seconds=seconds),
        captured_at=timezone.now() - timedelta(seconds=seconds),
    )


def img_sources(body: str) -> str:
    """Only the src attributes, so a tile's link to its day page does not
    count as the tile showing a picture."""
    return " ".join(part.split('"')[0] for part in body.split('<img src="')[1:])


class TestNothingIsVisibleSignedOut:
    def test_the_wall_redirects_to_the_sign_in(self, client: Client) -> None:
        response = client.get(reverse("review:wall"))

        assert response.status_code == 302
        assert "/login/" in response.headers["Location"]

    def test_a_frame_is_not_served(self, client: Client, device: Device) -> None:
        a_frame(device)

        response = client.get(reverse("review:live-frame", args=[device.pk]))

        assert response.status_code == 302
        assert AccessLog.objects.count() == 0


class TestAStaleFrameIsNotAPicture:
    def test_the_tile_says_so_instead_of_showing_the_last_one(
        self, signed_in: Client, device: Device
    ) -> None:
        age(a_frame(device), seconds=600)

        body = signed_in.get(reverse("review:wall")).content.decode()

        assert "Not reporting" in body
        # The point of the whole test class: a dimmed or captioned old picture
        # is still a picture of somebody's screen.
        assert reverse("review:live-frame", args=[device.pk]) not in img_sources(body)

    def test_the_endpoint_refuses_it_too(self, signed_in: Client, device: Device) -> None:
        """So the product has one answer to whether a frame is current, and a
        typed URL cannot produce a stale screen with no context around it."""
        age(a_frame(device), seconds=600)

        response = signed_in.get(reverse("review:live-frame", args=[device.pk]))

        assert response.status_code == 404
        assert AccessLog.objects.count() == 0

    def test_a_machine_that_never_sent_one_says_that_instead(
        self, signed_in: Client, device: Device
    ) -> None:
        """Which is a different thing from a machine that stopped, and has to
        read as a different sentence."""
        body = signed_in.get(reverse("review:wall")).content.decode()

        assert "No preview has arrived from this machine yet" in body

    def test_a_machine_awaiting_consent_says_what_it_is_waiting_for(
        self, signed_in: Client, device: Device
    ) -> None:
        device.status = DeviceStatus.PENDING_CONSENT
        device.save(update_fields=["status"])

        body = signed_in.get(reverse("review:wall")).content.decode()

        assert "accept the monitoring notice" in body


class TestAFreshFrameIsServedAndRecorded:
    def test_the_bytes_come_back(self, signed_in: Client, device: Device) -> None:
        a_frame(device)

        response = signed_in.get(reverse("review:live-frame", args=[device.pk]))

        assert response.status_code == 200
        assert response.headers["Content-Type"] == "image/webp"
        assert b"".join(response.streaming_content) == ONE_PIXEL_WEBP  # type: ignore[attr-defined]

    def test_watching_is_logged_against_the_watcher(
        self, signed_in: Client, device: Device, supervisor: User
    ) -> None:
        a_frame(device)

        signed_in.get(reverse("review:live-frame", args=[device.pk]))

        row = AccessLog.objects.get()
        assert row.actor is not None
        assert row.actor.user == supervisor
        assert row.device == device
        assert row.variant == ImageVariant.LIVE
        assert row.target_kind == AccessTarget.LIVE_FRAME
        # Kept apart from the retained screenshots deliberately: a live frame
        # is never part of history and must not read back as though it were.
        assert row.screenshot is None
        assert row.screenshot_id_text == ""

    def test_a_minute_of_watching_is_one_row_not_four(
        self, signed_in: Client, device: Device
    ) -> None:
        """A tile refreshes every fifteen seconds for as long as the page is
        open. Four identical rows a minute would bury the deliberate views the
        log exists to surface, and answer no question that one row does not."""
        a_frame(device)

        for _ in range(4):
            signed_in.get(reverse("review:live-frame", args=[device.pk]))

        assert AccessLog.objects.count() == 1

    def test_a_second_minute_of_watching_is_a_second_row(
        self, signed_in: Client, device: Device
    ) -> None:
        """So the run of rows still shows how long somebody watched and when
        they stopped. You cannot watch a minute without producing a row."""
        a_frame(device)
        signed_in.get(reverse("review:live-frame", args=[device.pk]))

        # Raw SQL, because the ORM refuses to update this table at all and
        # that refusal is the feature. Moving the clock is the only thing a
        # test can honestly do here.
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE audit_accesslog SET accessed_at = %s",
                [timezone.now() - timedelta(minutes=2)],
            )
        signed_in.get(reverse("review:live-frame", args=[device.pk]))

        assert AccessLog.objects.count() == 2

    def test_two_people_watching_are_two_records(
        self,
        signed_in: Client,
        device: Device,
        organization: Organization,
        client: Client,
    ) -> None:
        """The minute is per watcher. Collapsing two supervisors into one row
        would lose the only thing this log is for."""
        a_frame(device)
        other = User.objects.create_user(username="alex", password="correct-horse-battery")
        create_profile(user=other, organization=organization, role=Role.SUPERVISOR)

        signed_in.get(reverse("review:live-frame", args=[device.pk]))
        client.force_login(other)
        client.get(reverse("review:live-frame", args=[device.pk]))

        assert {row.actor_label for row in AccessLog.objects.all()} == {
            "sam (supervisor)",
            "alex (supervisor)",
        }

    def test_a_missing_file_is_refused_without_logging_a_view(
        self, signed_in: Client, device: Device, settings: Any, tmp_path: Path
    ) -> None:
        """Nothing was shown, so nothing is recorded as shown."""
        a_frame(device)
        settings.MEDIA_ROOT = str(tmp_path / "emptied")

        response = signed_in.get(reverse("review:live-frame", args=[device.pk]))

        assert response.status_code == 404
        assert AccessLog.objects.count() == 0


class TestScopeIsEnforced:
    def test_another_organizations_frame_is_not_found(self, signed_in: Client) -> None:
        """404 rather than 403. Telling a stranger that the machine exists is
        already telling them something."""
        theirs = _someone_elses_device()
        a_frame(theirs)

        response = signed_in.get(reverse("review:live-frame", args=[theirs.pk]))

        assert response.status_code == 404
        assert AccessLog.objects.count() == 0

    def test_another_organizations_machine_is_not_on_the_wall(self, signed_in: Client) -> None:
        _someone_elses_device()

        body = signed_in.get(reverse("review:wall")).content.decode()

        assert "THEIRS" not in body


class TestTheWallItself:
    def test_it_names_the_machines_and_links_to_their_days(
        self, signed_in: Client, device: Device
    ) -> None:
        a_frame(device)

        body = signed_in.get(reverse("review:wall")).content.decode()

        assert "WS-0001" in body
        assert reverse("review:device-day", args=[device.pk]) in body

    def test_it_says_these_previews_are_not_kept(self, signed_in: Client, device: Device) -> None:
        """The two streams are different promises, and the page showing the
        one that is thrown away has to say which it is."""
        body = signed_in.get(reverse("review:wall")).content.decode()

        assert "not kept" in body

    def test_it_tells_the_watcher_that_watching_is_recorded(
        self, signed_in: Client, device: Device
    ) -> None:
        body = signed_in.get(reverse("review:wall")).content.decode()

        assert "recorded against your name" in body

    def test_it_says_so_when_there_are_no_machines(self, signed_in: Client) -> None:
        body = signed_in.get(reverse("review:wall")).content.decode()

        assert "No machines are enrolled yet" in body


def _someone_elses_device() -> Device:
    other = Organization.objects.create(name="Other", slug="other")
    return Device.objects.create(
        organization=other,
        policy=create_policy(other, disclosure_text=DISCLOSURE, activate=True),
        hostname="THEIRS",
        machine_fingerprint="fp-theirs",
        status=DeviceStatus.ACTIVE,
    )
