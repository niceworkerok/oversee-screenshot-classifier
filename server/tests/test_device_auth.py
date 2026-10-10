"""Issuing a device token, and authenticating with it.

One opaque credential, stored only as a digest and checked on every request.
What this replaced, and what was given up, is in `apps/devices/auth.py`.

The cases that matter are narrower than they look. A token either matches a
live credential or it does not; the interesting behaviour is at the edges —
what a revoked device is told, and the fact that authentication answers who is
calling without deciding what they may do.
"""

from __future__ import annotations

import pytest
from django.utils import timezone
from rest_framework.test import APIRequestFactory

from apps.common.errors import ErrorCode, OverseeAPIError
from apps.devices.auth import (
    DeviceActor,
    DeviceTokenAuthentication,
    hash_credential,
    issue_device_token,
)
from apps.devices.models import Device, DeviceCredential, DeviceStatus
from apps.org.models import CapturePolicy, Organization
from apps.org.services import create_policy

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

pytestmark = pytest.mark.django_db

factory = APIRequestFactory()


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


def authenticate(header: str | None) -> tuple[DeviceActor, DeviceCredential] | None:
    request = factory.get("/api/v1/agent/policy")
    if header is not None:
        request = factory.get("/api/v1/agent/policy", HTTP_AUTHORIZATION=header)
    return DeviceTokenAuthentication().authenticate(request)


class TestIssuing:
    def test_only_the_digest_is_stored(self, device: Device) -> None:
        """The table cannot be read to obtain a working credential."""
        issued = issue_device_token(device)
        stored = DeviceCredential.objects.get(device=device)

        assert stored.token_hash == hash_credential(issued.plaintext)
        assert issued.plaintext not in str(stored.__dict__)

    def test_the_token_is_opaque(self, device: Device) -> None:
        """Not a JWT. It carries no claims, so there is nothing to read out of
        it and nothing that stays true after the server changes its mind."""
        issued = issue_device_token(device)

        assert issued.plaintext.count(".") != 2
        assert len(issued.plaintext) >= 40

    def test_issuing_again_revokes_the_previous_credential(self, device: Device) -> None:
        """Exactly one live credential per device.

        Two would mean a copy taken before a re-enrolment kept working, which
        is the one failure a non-rotating scheme cannot otherwise notice.
        """
        first = issue_device_token(device)
        second = issue_device_token(device)

        assert DeviceCredential.objects.filter(device=device, revoked_at__isnull=True).count() == 1
        assert first.credential.pk != second.credential.pk

        first.credential.refresh_from_db()
        assert first.credential.is_revoked

    def test_two_devices_get_different_tokens(
        self, organization: Organization, policy: CapturePolicy, device: Device
    ) -> None:
        other = Device.objects.create(
            organization=organization,
            policy=policy,
            hostname="WS-0002",
            machine_fingerprint="fp-0002",
            status=DeviceStatus.ACTIVE,
        )

        assert issue_device_token(device).plaintext != issue_device_token(other).plaintext


class TestCredentialHashing:
    def test_the_digest_is_hex_sha256(self) -> None:
        digest = hash_credential("some-credential")

        assert len(digest) == 64
        assert set(digest) <= set("0123456789abcdef")

    def test_hashing_does_not_normalise_its_input(self) -> None:
        """Unlike the enrolment code, which a person types.

        Normalising a base64url string would silently change what is hashed.
        """
        assert hash_credential("Ab-_") != hash_credential("ab__")


class TestSuccessfulAuthentication:
    def test_a_valid_token_identifies_the_device(self, device: Device) -> None:
        issued = issue_device_token(device)

        result = authenticate(f"Bearer {issued.plaintext}")

        assert result is not None
        assert result[0].device == device

    def test_the_device_is_bound_to_the_request(self, device: Device) -> None:
        """Views read request.device rather than re-deriving it."""
        issued = issue_device_token(device)
        request = factory.get(
            "/api/v1/agent/policy", HTTP_AUTHORIZATION=f"Bearer {issued.plaintext}"
        )

        DeviceTokenAuthentication().authenticate(request)

        assert request.device == device  # type: ignore[attr-defined]

    def test_the_scheme_is_case_insensitive(self, device: Device) -> None:
        issued = issue_device_token(device)

        assert authenticate(f"bearer {issued.plaintext}") is not None

    def test_the_actor_is_not_a_person(self, device: Device) -> None:
        """A device must not be mistaken for an account.

        pk is None so anything looking up an Oversee profile finds nothing
        rather than matching some unrelated user by primary key.
        """
        issued = issue_device_token(device)

        result = authenticate(f"Bearer {issued.plaintext}")

        assert result is not None
        assert result[0].is_authenticated
        assert result[0].pk is None


class TestNonDeviceRequests:
    def test_no_header_defers_to_other_authenticators(self) -> None:
        assert authenticate(None) is None

    def test_another_scheme_defers_too(self) -> None:
        assert authenticate("Basic abc123") is None

    def test_a_malformed_bearer_header_is_refused(self) -> None:
        with pytest.raises(OverseeAPIError) as refused:
            authenticate("Bearer")

        assert refused.value.error_code == ErrorCode.AUTHENTICATION_FAILED


class TestRejectedTokens:
    def test_gibberish_is_refused(self) -> None:
        with pytest.raises(OverseeAPIError) as refused:
            authenticate("Bearer not-a-real-token")

        assert refused.value.error_code == ErrorCode.AUTHENTICATION_FAILED

    def test_a_token_for_a_deleted_device_is_refused(self, device: Device) -> None:
        issued = issue_device_token(device)
        device.delete()

        with pytest.raises(OverseeAPIError) as refused:
            authenticate(f"Bearer {issued.plaintext}")

        assert refused.value.error_code == ErrorCode.AUTHENTICATION_FAILED

    def test_a_revoked_credential_says_the_device_was_withdrawn(self, device: Device) -> None:
        """The code matters more than the refusal.

        An agent answers `device_revoked` by stopping and purging its spool,
        and `authentication_failed` by retrying. Reporting the second when the
        first is true leaves a withdrawn machine retrying all day, and an
        agent that missed its policy poll finds out it was withdrawn exactly
        here.
        """
        issued = issue_device_token(device)
        DeviceCredential.objects.filter(pk=issued.credential.pk).update(revoked_at=timezone.now())

        with pytest.raises(OverseeAPIError) as refused:
            authenticate(f"Bearer {issued.plaintext}")

        assert refused.value.error_code == ErrorCode.DEVICE_REVOKED


class TestStatusIsNotAuthenticationsJob:
    @pytest.mark.parametrize(
        "status",
        [DeviceStatus.PENDING_CONSENT, DeviceStatus.ACTIVE],
    )
    def test_any_status_still_authenticates(self, device: Device, status: DeviceStatus) -> None:
        """A device awaiting consent must still be able to fetch the policy
        and post its acknowledgement. What it may do is the permission class's
        question, not this one."""
        device.status = status
        device.save(update_fields=["status"])
        issued = issue_device_token(device)

        assert authenticate(f"Bearer {issued.plaintext}") is not None

    def test_withdrawing_a_device_locks_it_out_on_its_next_request(self, device: Device) -> None:
        """The whole of what replaced rotation.

        The old scheme bounded a withdrawn device's access by the access
        token's lifetime — up to fifteen minutes of a machine that had been
        withdrawn still uploading. Checking the credential on every request
        means the next one is refused, whenever it comes.
        """
        from apps.devices.services import revoke_device

        issued = issue_device_token(device)
        assert authenticate(f"Bearer {issued.plaintext}") is not None

        revoke_device(device, reason="left the company")

        with pytest.raises(OverseeAPIError) as refused:
            authenticate(f"Bearer {issued.plaintext}")

        assert refused.value.error_code == ErrorCode.DEVICE_REVOKED
