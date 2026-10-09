"""Issuing device credentials, and authenticating with them.

The two credentials are deliberately different in kind, and the tests check
that difference holds: the access token is self-validating and short-lived, the
refresh credential is opaque and stored only as a digest.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIRequestFactory

from apps.common.errors import ErrorCode, OverseeAPIError
from apps.devices.auth import (
    DEVICE_ID_CLAIM,
    DeviceAccessToken,
    DeviceActor,
    DeviceJWTAuthentication,
    hash_credential,
    issue_device_tokens,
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


def authenticate(header: str | None) -> tuple[DeviceActor, DeviceAccessToken] | None:
    request = factory.get("/api/v1/agent/policy")
    if header is not None:
        request = factory.get("/api/v1/agent/policy", HTTP_AUTHORIZATION=header)
    return DeviceJWTAuthentication().authenticate(request)


class TestIssuing:
    def test_both_credentials_are_returned(self, device: Device) -> None:
        tokens = issue_device_tokens(device)

        assert tokens.access_token
        assert tokens.refresh_token
        assert tokens.access_token != tokens.refresh_token

    def test_the_access_token_names_the_device(self, device: Device) -> None:
        tokens = issue_device_tokens(device)

        decoded = DeviceAccessToken(tokens.access_token)  # type: ignore[arg-type]
        assert decoded.payload[DEVICE_ID_CLAIM] == str(device.pk)

    def test_the_access_token_is_short_lived(self, device: Device) -> None:
        """A stolen access token cannot be withdrawn, so its value is that it
        expires quickly."""
        tokens = issue_device_tokens(device)

        assert tokens.access_expires_at - timezone.now() <= timedelta(minutes=15)

    def test_the_refresh_credential_outlives_the_access_token(self, device: Device) -> None:
        tokens = issue_device_tokens(device)

        assert tokens.refresh_expires_at > tokens.access_expires_at

    def test_only_the_refresh_digest_is_stored(self, device: Device) -> None:
        """So a device can be cut off by revoking the row, and a copy of the
        database does not let anyone impersonate it."""
        tokens = issue_device_tokens(device)

        stored = DeviceCredential.objects.get(pk=tokens.credential.pk)
        assert stored.refresh_token_hash == hash_credential(tokens.refresh_token)
        assert tokens.refresh_token not in str(stored.__dict__)

    def test_the_refresh_credential_is_not_a_jwt(self, device: Device) -> None:
        """A self-validating refresh token could not be revoked, and reuse of
        one could not be detected."""
        tokens = issue_device_tokens(device)

        assert tokens.refresh_token.count(".") != 2

    def test_each_issue_creates_a_new_credential_row(self, device: Device) -> None:
        issue_device_tokens(device)
        issue_device_tokens(device)

        assert DeviceCredential.objects.filter(device=device).count() == 2

    def test_two_devices_get_different_tokens(
        self, organization: Organization, policy: CapturePolicy, device: Device
    ) -> None:
        other = Device.objects.create(
            organization=organization,
            policy=policy,
            hostname="WS-0002",
            machine_fingerprint="fp-0002",
        )

        assert issue_device_tokens(device).access_token != issue_device_tokens(other).access_token


class TestCredentialHashing:
    def test_the_digest_is_hex_sha256(self) -> None:
        digest = hash_credential("some-opaque-value")

        assert len(digest) == 64
        assert int(digest, 16) >= 0

    def test_hashing_does_not_normalise_its_input(self) -> None:
        """The enrolment-code hash strips separators and upper-cases, because a
        person types it. Doing that here would mangle a base64url credential
        and silently change what is hashed."""
        assert hash_credential("aB-cD_eF") != hash_credential("ABCDEF")


class TestSuccessfulAuthentication:
    def test_a_valid_token_identifies_the_device(self, device: Device) -> None:
        tokens = issue_device_tokens(device)

        result = authenticate(f"Bearer {tokens.access_token}")

        assert result is not None
        actor, _ = result
        assert actor.device == device

    def test_the_device_is_bound_to_the_request(self, device: Device) -> None:
        """Views read request.device rather than trusting anything in the
        payload."""
        tokens = issue_device_tokens(device)
        request = factory.get(
            "/api/v1/agent/policy", HTTP_AUTHORIZATION=f"Bearer {tokens.access_token}"
        )

        DeviceJWTAuthentication().authenticate(request)

        assert request.device == device  # type: ignore[attr-defined]

    def test_the_scheme_is_case_insensitive(self, device: Device) -> None:
        tokens = issue_device_tokens(device)

        assert authenticate(f"bearer {tokens.access_token}") is not None

    def test_the_actor_is_not_a_person(self, device: Device) -> None:
        """A device is not an account, so nothing should find an Oversee
        profile for it."""
        from apps.accounts.services import profile_of

        tokens = issue_device_tokens(device)
        result = authenticate(f"Bearer {tokens.access_token}")
        assert result is not None
        actor, _ = result

        assert actor.pk is None
        assert profile_of(actor) is None  # type: ignore[arg-type]


class TestNonDeviceRequests:
    def test_no_header_defers_to_other_authenticators(self) -> None:
        """A supervisor's session request must still get a turn."""
        assert authenticate(None) is None

    def test_another_scheme_defers_too(self) -> None:
        assert authenticate("Basic dXNlcjpwYXNz") is None

    def test_a_malformed_bearer_header_is_refused(self) -> None:
        with pytest.raises(OverseeAPIError) as exc:
            authenticate("Bearer")

        assert exc.value.error_code == ErrorCode.AUTHENTICATION_FAILED


class TestRejectedTokens:
    def test_gibberish_is_refused(self) -> None:
        with pytest.raises(OverseeAPIError) as exc:
            authenticate("Bearer not-a-token")

        assert exc.value.error_code == ErrorCode.AUTHENTICATION_FAILED

    def test_an_expired_token_reports_its_own_code(self, device: Device) -> None:
        """The agent's reaction differs: refresh and retry, rather than stop
        and re-enrol (specs/design.md §4.5)."""
        token = DeviceAccessToken()
        token[DEVICE_ID_CLAIM] = str(device.pk)
        token.set_exp(from_time=timezone.now() - timedelta(hours=2))

        with pytest.raises(OverseeAPIError) as exc:
            authenticate(f"Bearer {token}")

        assert exc.value.error_code == ErrorCode.TOKEN_EXPIRED

    def test_a_token_signed_with_another_key_is_refused(self, device: Device) -> None:
        import jwt
        from django.conf import settings

        forged = jwt.encode(
            {DEVICE_ID_CLAIM: str(device.pk), "token_type": "device_access"},
            "not-the-server-signing-key-but-long-enough-to-be-plausible",
            algorithm=str(settings.SIMPLE_JWT["ALGORITHM"]),
        )

        with pytest.raises(OverseeAPIError) as exc:
            authenticate(f"Bearer {forged}")

        assert exc.value.error_code == ErrorCode.AUTHENTICATION_FAILED

    def test_a_token_without_a_device_claim_is_refused(self) -> None:
        with pytest.raises(OverseeAPIError) as exc:
            authenticate(f"Bearer {DeviceAccessToken()}")

        assert exc.value.error_code == ErrorCode.AUTHENTICATION_FAILED

    def test_a_token_for_a_deleted_device_is_refused(self, device: Device) -> None:
        tokens = issue_device_tokens(device)
        device.delete()

        with pytest.raises(OverseeAPIError) as exc:
            authenticate(f"Bearer {tokens.access_token}")

        assert exc.value.error_code == ErrorCode.AUTHENTICATION_FAILED

    def test_a_token_of_another_type_is_refused(self, device: Device) -> None:
        """A credential minted for a different purpose must not work here."""
        import jwt
        from django.conf import settings

        wrong_kind = jwt.encode(
            {
                DEVICE_ID_CLAIM: str(device.pk),
                "token_type": "refresh",
                "exp": int((timezone.now() + timedelta(hours=1)).timestamp()),
                "jti": "abc123",
            },
            settings.SECRET_KEY,
            algorithm=str(settings.SIMPLE_JWT["ALGORITHM"]),
        )

        with pytest.raises(OverseeAPIError) as exc:
            authenticate(f"Bearer {wrong_kind}")

        assert exc.value.error_code == ErrorCode.AUTHENTICATION_FAILED


class TestStatusIsNotAuthenticationsJob:
    @pytest.mark.parametrize(
        "status",
        [DeviceStatus.PENDING_CONSENT, DeviceStatus.ACTIVE, DeviceStatus.DECOMMISSIONED],
    )
    def test_any_status_still_authenticates(self, device: Device, status: DeviceStatus) -> None:
        """A device awaiting consent must be able to fetch policy and post its
        acknowledgement, and a withdrawn one must be told why rather than
        merely refused. Permission is a separate decision."""
        device.status = status
        device.save()
        tokens = issue_device_tokens(device)

        result = authenticate(f"Bearer {tokens.access_token}")

        assert result is not None

    def test_a_revoked_device_still_authenticates(self, device: Device) -> None:
        device.status = DeviceStatus.REVOKED
        device.revoked_at = timezone.now()
        device.save()
        tokens = issue_device_tokens(device)

        result = authenticate(f"Bearer {tokens.access_token}")

        assert result is not None
        actor, _ = result
        assert actor.device.status == DeviceStatus.REVOKED
