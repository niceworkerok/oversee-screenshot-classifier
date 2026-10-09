"""Devices, enrolment tokens and credentials.

The rules worth pinning here are the ones that keep the record answerable
later: a revoked device must say when, a reinstalled agent must not split one
machine's history into two, and no secret may be readable from the table.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.db.utils import IntegrityError
from django.utils import timezone

from apps.devices.models import (
    Device,
    DeviceCredential,
    DeviceStatus,
    EnrollmentToken,
)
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
        os_version="Windows 11 24H2",
        agent_version="0.1.0",
    )


def make_token(
    organization: Organization, policy: CapturePolicy, **overrides: object
) -> EnrollmentToken:
    defaults: dict[str, object] = {
        "token_hash": "a" * 64,
        "expires_at": timezone.now() + timedelta(hours=48),
    }
    defaults.update(overrides)
    return EnrollmentToken.objects.create(organization=organization, policy=policy, **defaults)


class TestDeviceIdentity:
    def test_the_id_is_a_time_ordered_uuid(self, device: Device) -> None:
        assert device.id.version == 7

    def test_each_device_gets_a_distinct_id(
        self, organization: Organization, policy: CapturePolicy, device: Device
    ) -> None:
        """Ordering is only guaranteed across milliseconds, and two rows made
        in one test land in the same one, so that property is tested in
        test_ids.py with real time between calls rather than asserted here."""
        other = Device.objects.create(
            organization=organization,
            policy=policy,
            hostname="WS-0002",
            machine_fingerprint="fp-0002",
        )

        assert device.id != other.id

    def test_a_fingerprint_is_unique_within_an_organization(
        self, organization: Organization, policy: CapturePolicy, device: Device
    ) -> None:
        """Reinstalling the agent must re-enrol the same device rather than
        splitting one machine's history in two."""
        with pytest.raises(IntegrityError):
            Device.objects.create(
                organization=organization,
                policy=policy,
                hostname="WS-0001-again",
                machine_fingerprint=device.machine_fingerprint,
            )

    def test_two_organizations_may_see_the_same_fingerprint(
        self, policy: CapturePolicy, device: Device
    ) -> None:
        other_org = Organization.objects.create(name="Beta", slug="beta")
        other_policy = create_policy(other_org, disclosure_text=DISCLOSURE, activate=True)

        Device.objects.create(
            organization=other_org,
            policy=other_policy,
            hostname="WS-0001",
            machine_fingerprint=device.machine_fingerprint,
        )

        assert Device.objects.count() == 2


class TestDeviceStatus:
    def test_a_new_device_waits_for_consent(self, device: Device) -> None:
        """Capture may not begin before the monitored person has acknowledged
        the disclosure (specs/constitution.md P1)."""
        assert device.status == DeviceStatus.PENDING_CONSENT
        assert device.may_capture is False

    def test_only_an_active_device_may_capture(self, device: Device) -> None:
        device.status = DeviceStatus.ACTIVE

        assert device.may_capture is True

    @pytest.mark.parametrize("status", [DeviceStatus.REVOKED, DeviceStatus.DECOMMISSIONED])
    def test_a_withdrawn_device_may_not_capture(self, device: Device, status: DeviceStatus) -> None:
        device.status = status

        assert device.may_capture is False

    def test_a_revoked_device_must_record_when(self, device: Device) -> None:
        """Otherwise there is no answer to "when did monitoring stop", which is
        exactly the question asked afterwards."""
        device.status = DeviceStatus.REVOKED

        with pytest.raises(IntegrityError):
            device.save()

    def test_a_revoked_device_with_a_timestamp_is_accepted(self, device: Device) -> None:
        device.status = DeviceStatus.REVOKED
        device.revoked_at = timezone.now()
        device.save()

        device.refresh_from_db()
        assert device.revoked_at is not None


class TestDeviceLiveness:
    def test_a_device_that_never_reported_is_offline(self, device: Device) -> None:
        assert device.last_heartbeat_at is None
        assert device.is_online is False

    def test_a_recent_heartbeat_means_online(self, device: Device) -> None:
        device.last_heartbeat_at = timezone.now()

        assert device.is_online is True

    def test_one_missed_heartbeat_does_not_mean_offline(self, device: Device) -> None:
        """A single dropped request must not make a working machine look like
        an absent person."""
        interval = device.policy.heartbeat_interval_seconds
        device.last_heartbeat_at = timezone.now() - timedelta(seconds=interval + 1)

        assert device.is_online is True

    def test_three_missed_heartbeats_means_offline(self, device: Device) -> None:
        interval = device.policy.heartbeat_interval_seconds
        device.last_heartbeat_at = timezone.now() - timedelta(seconds=interval * 3 + 1)

        assert device.is_online is False

    def test_counters_start_at_zero(self, device: Device) -> None:
        assert device.spool_depth == 0
        assert device.clock_offset_ms == 0
        assert device.last_capture_at is None


class TestPolicyBinding:
    def test_a_policy_in_use_cannot_be_deleted(self, device: Device, policy: CapturePolicy) -> None:
        """The rules that produced a capture must stay on record."""
        with pytest.raises(ProtectedError):
            policy.delete()

    def test_a_device_with_no_applied_version_counts_as_stale(self, device: Device) -> None:
        assert device.policy_version_applied is None
        assert device.is_policy_stale is True

    def test_an_agent_on_the_current_version_is_not_stale(self, device: Device) -> None:
        device.policy_version_applied = device.policy.version

        assert device.is_policy_stale is False

    def test_an_agent_on_an_older_version_is_stale(self, device: Device) -> None:
        device.policy_version_applied = device.policy.version - 1

        assert device.is_policy_stale is True

    def test_a_bad_timezone_is_refused(self, device: Device) -> None:
        device.device_timezone = "Mars/Olympus"

        with pytest.raises(ValidationError) as exc:
            device.full_clean()

        assert "device_timezone" in exc.value.message_dict


class TestEnrollmentToken:
    def test_only_a_digest_is_stored(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """A copy of this table must not let anyone enrol a machine."""
        token = make_token(organization, policy)

        secret_fields = {
            field.name for field in EnrollmentToken._meta.fields if "token" in field.name.lower()
        }
        assert secret_fields == {"token_hash"}
        assert len(token.token_hash) == 64

    def test_a_digest_is_unique(self, organization: Organization, policy: CapturePolicy) -> None:
        make_token(organization, policy, token_hash="b" * 64)

        with pytest.raises(IntegrityError):
            make_token(organization, policy, token_hash="b" * 64)

    def test_a_fresh_token_is_usable(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        token = make_token(organization, policy)

        assert token.is_usable is True
        assert token.state == "usable"

    def test_an_expired_token_is_not_usable(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        token = make_token(organization, policy, expires_at=timezone.now() - timedelta(minutes=1))

        assert token.is_expired is True
        assert token.is_usable is False
        assert token.state == "expired"

    def test_a_consumed_token_is_not_usable(
        self, organization: Organization, policy: CapturePolicy, device: Device
    ) -> None:
        token = make_token(
            organization, policy, consumed_at=timezone.now(), consumed_by_device=device
        )

        assert token.is_consumed is True
        assert token.is_usable is False
        assert token.state == "consumed"

    def test_consumed_takes_priority_over_expired_in_display(
        self, organization: Organization, policy: CapturePolicy, device: Device
    ) -> None:
        """A token that was used and has since lapsed should read as used; that
        is the more informative answer when an enrolment is queried."""
        token = make_token(
            organization,
            policy,
            consumed_at=timezone.now() - timedelta(days=3),
            consumed_by_device=device,
            expires_at=timezone.now() - timedelta(days=2),
        )

        assert token.state == "consumed"

    def test_a_consumed_token_must_name_its_device(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        with pytest.raises(IntegrityError):
            make_token(organization, policy, consumed_at=timezone.now())

    def test_one_device_per_token(
        self, organization: Organization, policy: CapturePolicy, device: Device
    ) -> None:
        make_token(
            organization,
            policy,
            token_hash="c" * 64,
            consumed_at=timezone.now(),
            consumed_by_device=device,
        )

        with pytest.raises(IntegrityError):
            make_token(
                organization,
                policy,
                token_hash="d" * 64,
                consumed_at=timezone.now(),
                consumed_by_device=device,
            )


class TestDeviceCredential:
    def make_credential(self, device: Device, **overrides: object) -> DeviceCredential:
        defaults: dict[str, object] = {
            "refresh_token_hash": "e" * 64,
            "expires_at": timezone.now() + timedelta(days=30),
        }
        defaults.update(overrides)
        return DeviceCredential.objects.create(device=device, **defaults)

    def test_only_a_digest_is_stored(self, device: Device) -> None:
        self.make_credential(device)

        stored = {
            field.name for field in DeviceCredential._meta.fields if "token" in field.name.lower()
        }
        assert stored == {"refresh_token_hash"}

    def test_a_fresh_credential_is_usable(self, device: Device) -> None:
        credential = self.make_credential(device)

        assert credential.is_usable is True
        assert credential.state == "usable"

    def test_a_used_credential_is_not_usable(self, device: Device) -> None:
        """A second exchange of the same credential is the signal that one was
        stolen, which is why used rows are kept rather than deleted."""
        credential = self.make_credential(device, used_at=timezone.now())

        assert credential.was_used is True
        assert credential.is_usable is False
        assert credential.state == "used"

    def test_a_revoked_credential_is_not_usable(self, device: Device) -> None:
        credential = self.make_credential(device, revoked_at=timezone.now())

        assert credential.is_usable is False
        assert credential.state == "revoked"

    def test_an_expired_credential_is_not_usable(self, device: Device) -> None:
        credential = self.make_credential(device, expires_at=timezone.now() - timedelta(minutes=1))

        assert credential.is_usable is False
        assert credential.state == "expired"

    def test_a_digest_is_unique_across_devices(
        self, organization: Organization, policy: CapturePolicy, device: Device
    ) -> None:
        other = Device.objects.create(
            organization=organization,
            policy=policy,
            hostname="WS-0002",
            machine_fingerprint="fp-0002",
        )
        self.make_credential(device, refresh_token_hash="f" * 64)

        with pytest.raises(IntegrityError):
            self.make_credential(other, refresh_token_hash="f" * 64)

    def test_rotation_links_the_old_credential_to_the_new_one(self, device: Device) -> None:
        old = self.make_credential(device, refresh_token_hash="1" * 64)
        new = self.make_credential(device, refresh_token_hash="2" * 64)

        old.rotated_to = new
        old.used_at = timezone.now()
        old.save()

        assert new.rotated_from == old

    def test_deleting_a_device_removes_its_credentials(self, device: Device) -> None:
        self.make_credential(device)

        device.delete()

        assert DeviceCredential.objects.count() == 0
