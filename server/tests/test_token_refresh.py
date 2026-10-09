"""Exchanging a refresh credential.

The agent's access token lives fifteen minutes, so without this endpoint an
agent stops working a quarter of an hour after it enrols. That is why it
exists; the reason it is interesting is what happens when a credential is
presented twice.

A refresh token is exchanged exactly once and the agent stores the
replacement, so a second presentation means either the agent lost the
replacement after the server committed it, or somebody else has a copy. From
the server those are indistinguishable, and only one of them is dangerous — so
the device is revoked. That costs a legitimate device a visible, recoverable
re-enrolment and ends a thief's access immediately (specs/spec.md FR-A2).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.audit.models import AuditEvent
from apps.common.errors import ErrorCode
from apps.devices.auth import hash_credential, issue_device_tokens
from apps.devices.models import Device, DeviceCredential, DeviceStatus
from apps.devices.services import (
    RefreshTokenExpiredError,
    RefreshTokenReusedError,
    RefreshTokenUnknownError,
    record_consent,
    rotate_device_credential,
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
    device = Device.objects.create(
        organization=organization,
        policy=policy,
        hostname="WS-0001",
        machine_fingerprint="fp-0001",
        status=DeviceStatus.PENDING_CONSENT,
    )
    record_consent(
        device,
        disclosure_sha256=policy.disclosure_sha256,
        acknowledged_at=timezone.now(),
    )
    device.refresh_from_db()
    return device


def refresh(client: APIClient, token: str) -> Any:
    return client.post(reverse("agent:token-refresh"), {"refresh_token": token}, format="json")


@pytest.fixture
def anonymous() -> APIClient:
    return APIClient()


class TestExchangingACredential:
    def test_a_valid_credential_returns_a_new_pair(
        self, anonymous: APIClient, device: Device
    ) -> None:
        issued = issue_device_tokens(device)

        response = refresh(anonymous, issued.refresh_token)

        assert response.status_code == 200, response.content
        body = response.json()
        assert body["access_token"]
        assert body["refresh_token"]
        assert body["refresh_token"] != issued.refresh_token

    def test_the_new_access_token_works(self, anonymous: APIClient, device: Device) -> None:
        issued = issue_device_tokens(device)

        new_access = refresh(anonymous, issued.refresh_token).json()["access_token"]

        agent = APIClient()
        agent.credentials(HTTP_AUTHORIZATION=f"Bearer {new_access}")
        assert agent.get(reverse("agent:policy")).status_code == 200

    def test_no_authentication_is_required(self, anonymous: APIClient, device: Device) -> None:
        """This is what an agent calls because its access token expired, so
        requiring one would be circular. The credential in the body is the
        authentication."""
        issued = issue_device_tokens(device)

        assert refresh(anonymous, issued.refresh_token).status_code == 200

    def test_the_old_credential_is_marked_used(self, anonymous: APIClient, device: Device) -> None:
        issued = issue_device_tokens(device)

        refresh(anonymous, issued.refresh_token)

        issued.credential.refresh_from_db()
        assert issued.credential.was_used is True
        assert issued.credential.is_usable is False

    def test_the_chain_is_recorded(self, anonymous: APIClient, device: Device) -> None:
        """So an auditor can follow which credential replaced which."""
        issued = issue_device_tokens(device)

        refresh(anonymous, issued.refresh_token)

        issued.credential.refresh_from_db()
        assert issued.credential.rotated_to is not None

    def test_the_rotation_is_audited(self, anonymous: APIClient, device: Device) -> None:
        issued = issue_device_tokens(device)

        refresh(anonymous, issued.refresh_token)

        assert AuditEvent.objects.filter(action="device.credential_rotated").exists()

    def test_a_credential_can_be_rotated_repeatedly(
        self, anonymous: APIClient, device: Device
    ) -> None:
        """A long-running agent refreshes every fifteen minutes for weeks."""
        token = issue_device_tokens(device).refresh_token

        for _ in range(5):
            response = refresh(anonymous, token)
            assert response.status_code == 200, response.content
            token = response.json()["refresh_token"]

        device.refresh_from_db()
        assert device.status == DeviceStatus.ACTIVE

    def test_the_plaintext_is_never_stored(self, anonymous: APIClient, device: Device) -> None:
        """Only a digest is kept, so the table cannot be read to obtain a
        working credential."""
        issued = issue_device_tokens(device)
        new_token = refresh(anonymous, issued.refresh_token).json()["refresh_token"]

        stored = set(DeviceCredential.objects.values_list("refresh_token_hash", flat=True))

        assert new_token not in stored
        assert hash_credential(new_token) in stored


class TestReuse:
    """The case this endpoint exists to handle safely."""

    def test_a_second_exchange_is_refused(self, anonymous: APIClient, device: Device) -> None:
        issued = issue_device_tokens(device)
        refresh(anonymous, issued.refresh_token)

        response = refresh(anonymous, issued.refresh_token)

        assert response.status_code == 401
        assert response.json()["code"] == ErrorCode.REFRESH_REUSED.value

    def test_the_device_is_revoked(self, anonymous: APIClient, device: Device) -> None:
        """Not just the credential. The server cannot tell a lost replacement
        from a stolen copy, and only one of those is dangerous."""
        issued = issue_device_tokens(device)
        refresh(anonymous, issued.refresh_token)

        refresh(anonymous, issued.refresh_token)

        device.refresh_from_db()
        assert device.status == DeviceStatus.REVOKED
        assert device.revoked_at is not None

    def test_the_newer_credential_stops_working_too(
        self, anonymous: APIClient, device: Device
    ) -> None:
        """Revocation has to end the thief's access, which means the credential
        they would have obtained is dead as well."""
        issued = issue_device_tokens(device)
        newer = refresh(anonymous, issued.refresh_token).json()["refresh_token"]

        refresh(anonymous, issued.refresh_token)

        # 403 device_revoked rather than 401: the device is withdrawn, which is
        # the terminal stop-and-purge signal the agent acts on.
        assert refresh(anonymous, newer).status_code == 403

    def test_the_access_token_stops_working(self, anonymous: APIClient, device: Device) -> None:
        issued = issue_device_tokens(device)
        access = refresh(anonymous, issued.refresh_token).json()["access_token"]

        refresh(anonymous, issued.refresh_token)

        agent = APIClient()
        agent.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        response = agent.get(reverse("agent:policy"))
        assert response.status_code == 403
        assert response.json()["code"] == ErrorCode.DEVICE_REVOKED.value

    def test_the_reuse_is_recorded_as_a_security_event(
        self, anonymous: APIClient, device: Device
    ) -> None:
        """A run of these is what credential theft looks like, so it has to be
        visible to an auditor rather than only in a log file."""
        issued = issue_device_tokens(device)
        refresh(anonymous, issued.refresh_token)

        refresh(anonymous, issued.refresh_token)

        event = AuditEvent.objects.filter(action="security.refresh_token_reused").latest(
            "occurred_at"
        )
        assert event.detail["credential_id"] == issued.credential.pk
        assert event.detail["first_used_at"] is not None

    def test_the_refusal_is_terminal(self, anonymous: APIClient, device: Device) -> None:
        """The agent must stop rather than retry: the device is revoked and
        retrying cannot change that."""
        from apps.common.errors import ERROR_SPECS

        assert ERROR_SPECS[ErrorCode.REFRESH_REUSED].terminal is True


class TestRefusals:
    def test_an_unknown_credential(self, anonymous: APIClient, device: Device) -> None:
        response = refresh(anonymous, "not-a-real-credential")

        assert response.status_code == 401
        assert response.json()["code"] == ErrorCode.AUTHENTICATION_FAILED.value

    def test_an_unknown_credential_revokes_nothing(
        self, anonymous: APIClient, device: Device
    ) -> None:
        """A guess is not evidence against a device that never issued it."""
        refresh(anonymous, "not-a-real-credential")

        device.refresh_from_db()
        assert device.status == DeviceStatus.ACTIVE

    def test_an_expired_credential(self, anonymous: APIClient, device: Device) -> None:
        issued = issue_device_tokens(device)
        DeviceCredential.objects.filter(pk=issued.credential.pk).update(
            expires_at=timezone.now() - timedelta(days=1)
        )

        response = refresh(anonymous, issued.refresh_token)

        assert response.status_code == 401
        assert response.json()["code"] == ErrorCode.AUTHENTICATION_FAILED.value

    def test_expiry_and_absence_look_the_same_to_the_caller(
        self, anonymous: APIClient, device: Device
    ) -> None:
        """Telling an unauthenticated caller whether a credential exists but
        has expired, or never existed, is an oracle for no benefit: the agent's
        answer to either is to enrol again."""
        issued = issue_device_tokens(device)
        DeviceCredential.objects.filter(pk=issued.credential.pk).update(
            expires_at=timezone.now() - timedelta(days=1)
        )

        expired = refresh(anonymous, issued.refresh_token)
        unknown = refresh(anonymous, "not-a-real-credential")

        assert expired.json()["code"] == unknown.json()["code"]

    def test_a_revoked_credential(self, anonymous: APIClient, device: Device) -> None:
        issued = issue_device_tokens(device)
        DeviceCredential.objects.filter(pk=issued.credential.pk).update(revoked_at=timezone.now())

        response = refresh(anonymous, issued.refresh_token)

        assert response.status_code == 403
        assert response.json()["code"] == ErrorCode.DEVICE_REVOKED.value

    def test_a_revoked_device_cannot_refresh(self, anonymous: APIClient, device: Device) -> None:
        """Revocation revokes credentials too, so this is the same path — but
        it is the one an administrator actually triggers."""
        from apps.devices.services import revoke_device

        issued = issue_device_tokens(device)
        revoke_device(device, reason="test")

        response = refresh(anonymous, issued.refresh_token)

        assert response.status_code == 403

    def test_a_missing_body(self, anonymous: APIClient) -> None:
        response = anonymous.post(reverse("agent:token-refresh"), {}, format="json")

        assert response.status_code == 400

    def test_a_blank_credential(self, anonymous: APIClient) -> None:
        response = refresh(anonymous, "")

        assert response.status_code == 400

    def test_a_form_body_is_refused(self, anonymous: APIClient, device: Device) -> None:
        """JSON only, like the other agent endpoints that carry no file."""
        issued = issue_device_tokens(device)

        response = anonymous.post(
            reverse("agent:token-refresh"),
            {"refresh_token": issued.refresh_token},
            format="multipart",
        )

        assert response.status_code == 415

    def test_it_is_throttled(self, anonymous: APIClient, device: Device, monkeypatch: Any) -> None:
        """The body is a bearer secret, so an unthrottled endpoint is somewhere
        to guess at them."""
        from apps.devices.views import EnrollmentThrottle

        monkeypatch.setattr(EnrollmentThrottle, "rate", "3/min", raising=False)

        statuses = [refresh(anonymous, "whatever").status_code for _ in range(5)]

        assert statuses.count(429) == 2


class TestConcurrentRefresh:
    def test_claiming_the_credential_is_atomic(self, device: Device) -> None:
        """Two refreshes racing on a flaky network must not both mint a token.

        Simulated by claiming the credential underneath the service, which is
        what the losing request sees. Without the conditional claim both would
        pass the reuse check, both would issue, one would be orphaned, and the
        next refresh would look like reuse — revoking a device for the agent's
        own retry.
        """
        issued = issue_device_tokens(device)
        DeviceCredential.objects.filter(pk=issued.credential.pk).update(used_at=timezone.now())

        with pytest.raises(RefreshTokenReusedError):
            rotate_device_credential(issued.refresh_token)

    def test_only_one_new_credential_exists_after_a_rotation(self, device: Device) -> None:
        issued = issue_device_tokens(device)
        before = DeviceCredential.objects.count()

        rotate_device_credential(issued.refresh_token)

        assert DeviceCredential.objects.count() == before + 1


class TestTheServiceDirectly:
    def test_an_unknown_token_raises_its_own_error(self, device: Device) -> None:
        with pytest.raises(RefreshTokenUnknownError):
            rotate_device_credential("nonsense")

    def test_an_expired_token_raises_its_own_error(self, device: Device) -> None:
        issued = issue_device_tokens(device)
        DeviceCredential.objects.filter(pk=issued.credential.pk).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )

        with pytest.raises(RefreshTokenExpiredError):
            rotate_device_credential(issued.refresh_token)

    def test_a_refusal_still_leaves_its_audit_row(self, device: Device) -> None:
        """The mistake that cost enrolment and consent their audit trails
        earlier in this project: wrapping the whole function in a transaction
        rolls back the record of the refusal along with the refusal."""
        issued = issue_device_tokens(device)
        rotate_device_credential(issued.refresh_token)

        with pytest.raises(RefreshTokenReusedError):
            rotate_device_credential(issued.refresh_token)

        assert AuditEvent.objects.filter(action="security.refresh_token_reused").exists()
