"""The record of who was shown a picture of someone's screen.

This log is the one that makes supervision accountable, so the tests push on
the two ways it could quietly stop working: a row that can be edited, and a row
that stops making sense once the image, the device or the account it names has
been deleted.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.db.utils import IntegrityError
from django.utils import timezone

from apps.accounts.models import Role, UserProfile
from apps.accounts.services import create_profile
from apps.audit.context import bind_audit_context, clear_audit_context
from apps.audit.models import (
    SYSTEM_ACTOR_LABEL,
    AccessLog,
    AccessTarget,
    AuditLogImmutableError,
    ImageVariant,
)
from apps.captures.models import CaptureGroup, CaptureReason, ImageAsset, Screenshot
from apps.devices.models import Device, DeviceStatus
from apps.org.models import CapturePolicy, Organization
from apps.org.services import create_policy

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_context() -> None:
    clear_audit_context()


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


@pytest.fixture
def supervisor(organization: Organization) -> UserProfile:
    account = User.objects.create_user(username="dana", password="unused")
    return create_profile(account, organization, Role.SUPERVISOR)


@pytest.fixture
def screenshot(device: Device) -> Screenshot:
    payload = b"an-image"
    asset = ImageAsset.objects.create(
        sha256=hashlib.sha256(payload).hexdigest(),
        byte_size=len(payload),
        width=1920,
        height=1080,
    )
    group = CaptureGroup.objects.create(
        device=device,
        captured_at=timezone.now() - timedelta(hours=2),
        reason=CaptureReason.INTERVAL,
    )
    return Screenshot.objects.create(
        group=group,
        device=device,
        captured_at=group.captured_at,
        asset=asset,
    )


class TestRecordingAView:
    def test_a_view_is_recorded(self, screenshot: Screenshot, supervisor: UserProfile) -> None:
        row = AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )

        assert row.pk is not None
        assert row.target_kind == AccessTarget.SCREENSHOT

    def test_the_row_names_who_looked(
        self, screenshot: Screenshot, supervisor: UserProfile
    ) -> None:
        row = AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )

        assert row.actor == supervisor
        assert "dana" in row.actor_label

    def test_the_row_names_whose_screen_it_was(
        self, screenshot: Screenshot, supervisor: UserProfile
    ) -> None:
        row = AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )

        assert row.device == screenshot.device
        assert row.device_label == "WS-0001"

    def test_the_row_separates_when_it_was_taken_from_when_it_was_seen(
        self, screenshot: Screenshot, supervisor: UserProfile
    ) -> None:
        """Both questions get asked: what moment was looked at, and when."""
        row = AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )

        assert row.captured_at == screenshot.captured_at
        assert row.accessed_at > screenshot.captured_at

    @pytest.mark.parametrize("variant", list(ImageVariant))
    def test_the_rendering_is_recorded(
        self, screenshot: Screenshot, supervisor: UserProfile, variant: ImageVariant
    ) -> None:
        """A thumbnail is a glance while scrolling; opening the full image is a
        deliberate look, and the two should be distinguishable."""
        row = AccessLog.objects.record_view(
            screenshot=screenshot, variant=variant, actor=supervisor
        )

        assert row.variant == variant

    def test_the_actor_comes_from_the_request_when_not_given(
        self, screenshot: Screenshot, supervisor: UserProfile
    ) -> None:
        bind_audit_context(actor=supervisor, source_ip="10.0.0.9", request_id="req-abcdef12")

        row = AccessLog.objects.record_view(screenshot=screenshot, variant=ImageVariant.THUMB)

        assert row.actor == supervisor
        assert row.source_ip == "10.0.0.9"
        assert row.request_id == "req-abcdef12"

    def test_a_view_with_no_actor_is_attributed_to_the_system(self, screenshot: Screenshot) -> None:
        row = AccessLog.objects.record_view(screenshot=screenshot, variant=ImageVariant.THUMB)

        assert row.actor is None
        assert row.actor_label == SYSTEM_ACTOR_LABEL


class TestLiveFrameViews:
    def test_a_live_frame_view_is_recorded_too(
        self, device: Device, supervisor: UserProfile
    ) -> None:
        """A preview frame is not retained, but it is still a picture of
        somebody's screen."""
        row = AccessLog.objects.record_view(
            device=device, variant=ImageVariant.LIVE, actor=supervisor
        )

        assert row.target_kind == AccessTarget.LIVE_FRAME
        assert row.device == device
        assert row.screenshot is None

    def test_a_screenshot_view_must_name_its_screenshot(
        self, device: Device, supervisor: UserProfile
    ) -> None:
        """A row that does not say what was looked at answers no question."""
        with pytest.raises(IntegrityError):
            AccessLog.objects.create(
                actor=supervisor,
                device=device,
                target_kind=AccessTarget.SCREENSHOT,
                screenshot_id_text="",
                variant=ImageVariant.FULL,
            )


class TestImmutability:
    def test_a_row_cannot_be_changed(self, screenshot: Screenshot, supervisor: UserProfile) -> None:
        row = AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )
        row.variant = ImageVariant.THUMB

        with pytest.raises(AuditLogImmutableError):
            row.save()

    def test_a_row_cannot_be_deleted(self, screenshot: Screenshot, supervisor: UserProfile) -> None:
        row = AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )

        with pytest.raises(AuditLogImmutableError):
            row.delete()

    def test_a_queryset_cannot_be_rewritten(
        self, screenshot: Screenshot, supervisor: UserProfile
    ) -> None:
        AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )

        with pytest.raises(AuditLogImmutableError):
            AccessLog.objects.all().update(variant=ImageVariant.THUMB)

        with pytest.raises(AuditLogImmutableError):
            AccessLog.objects.all().delete()


class TestTheRowOutlivesWhatItDescribes:
    def test_it_survives_the_screenshot_being_deleted(
        self, screenshot: Screenshot, supervisor: UserProfile
    ) -> None:
        """Captures expire after thirty days; the record of who looked at them
        does not, because the accountability outlives the image."""
        screenshot_id = str(screenshot.pk)
        AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )

        screenshot.group.delete()

        row = AccessLog.objects.first()
        assert row is not None
        assert row.screenshot is None
        assert row.screenshot_id_text == screenshot_id
        assert row.captured_at is not None

    def test_it_survives_the_device_being_deleted(
        self, screenshot: Screenshot, supervisor: UserProfile
    ) -> None:
        AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )

        screenshot.device.delete()

        row = AccessLog.objects.first()
        assert row is not None
        assert row.device is None
        assert row.device_label == "WS-0001"

    def test_it_survives_the_reviewer_leaving(
        self, screenshot: Screenshot, supervisor: UserProfile
    ) -> None:
        """Otherwise the row would say somebody looked at this without saying
        who, which is not accountability."""
        AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )

        supervisor.user.delete()

        row = AccessLog.objects.first()
        assert row is not None
        assert row.actor is None
        assert "dana" in row.actor_label


class TestQuestionsItAnswers:
    def test_who_looked_at_this_capture(
        self, screenshot: Screenshot, supervisor: UserProfile, organization: Organization
    ) -> None:
        other = create_profile(
            User.objects.create_user(username="morgan", password="unused"),
            organization,
            Role.ADMIN,
        )
        AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.THUMB, actor=supervisor
        )
        AccessLog.objects.record_view(screenshot=screenshot, variant=ImageVariant.FULL, actor=other)

        viewers = {row.actor_label for row in AccessLog.objects.for_screenshot(screenshot.pk)}

        assert len(viewers) == 2

    def test_the_question_still_answers_after_the_image_is_gone(
        self, screenshot: Screenshot, supervisor: UserProfile
    ) -> None:
        screenshot_id = screenshot.pk
        AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )

        screenshot.group.delete()

        assert AccessLog.objects.for_screenshot(screenshot_id).count() == 1

    def test_what_did_this_reviewer_look_at(
        self, screenshot: Screenshot, supervisor: UserProfile
    ) -> None:
        AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )

        assert AccessLog.objects.by_actor(supervisor).count() == 1

    def test_newest_first(self, screenshot: Screenshot, supervisor: UserProfile) -> None:
        first = AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.THUMB, actor=supervisor
        )
        second = AccessLog.objects.record_view(
            screenshot=screenshot, variant=ImageVariant.FULL, actor=supervisor
        )

        assert list(AccessLog.objects.all()[:2]) == [second, first]
