"""Enrolling a workstation over HTTP.

The refusals matter as much as the happy path, and each has to be
distinguishable: an administrator helping someone enrol needs to tell a typo
from a code that has lapsed from one somebody else already used.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.urls import reverse
from rest_framework.test import APIClient

from apps.common.errors import ErrorCode
from apps.devices.models import Device, DeviceStatus
from apps.devices.services import issue_enrollment_token
from apps.org.models import CapturePolicy, Organization
from apps.org.services import clone_to_new_version, create_policy

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_throttle_counters() -> None:
    """Throttle counters live in the cache and outlast a test otherwise."""
    cache.clear()


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme Logistics", slug="acme")


@pytest.fixture
def policy(organization: Organization) -> CapturePolicy:
    return create_policy(organization, disclosure_text=DISCLOSURE, activate=True)


@pytest.fixture
def client() -> APIClient:
    return APIClient()


def payload(code: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "enrollment_code": code,
        "hostname": "WS-0001",
        "machine_fingerprint": "fp-0001",
        "os_version": "Windows 11 24H2",
        "agent_version": "0.1.0",
        "os_username": "ACME\\dana",
        "device_timezone": "Europe/London",
        "display_topology": [
            {"index": 0, "width": 2560, "height": 1440, "is_primary": True},
            {"index": 1, "width": 1920, "height": 1080},
        ],
    }
    body.update(overrides)
    return body


def enrol(client: APIClient, code: str, **overrides: Any) -> Any:
    return client.post(reverse("agent:enroll"), payload(code, **overrides), format="json")


class TestSuccessfulEnrolment:
    def test_a_device_is_created(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy)

        response = enrol(client, issued.plaintext)

        assert response.status_code == 200
        assert Device.objects.filter(hostname="WS-0001").exists()

    def test_the_device_token_is_returned(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy)

        body = enrol(client, issued.plaintext).json()

        # One credential, returned once. It does not expire, so there is no
        # second token and no expiry to compare.
        assert body["device_token"]
        assert "access_token" not in body
        assert "refresh_token" not in body

    def test_the_device_starts_awaiting_consent(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Enrolling does not begin monitoring (specs/constitution.md P1)."""
        issued = issue_enrollment_token(organization, policy)

        body = enrol(client, issued.plaintext).json()

        assert body["device_status"] == DeviceStatus.PENDING_CONSENT

    def test_the_policy_comes_back_with_the_disclosure_to_show(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """The agent cannot show a notice it has not been given."""
        issued = issue_enrollment_token(organization, policy)

        document = enrol(client, issued.plaintext).json()["policy"]

        assert document["disclosure_text"] == DISCLOSURE
        assert document["disclosure_sha256"] == policy.disclosure_sha256
        assert document["policy_version"] == policy.version

    def test_the_policy_carries_every_value_the_agent_needs(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """An agent holds no defaults of its own: one that invented a capture
        interval would be monitoring on terms nobody approved (FR-L1)."""
        issued = issue_enrollment_token(organization, policy)

        document = enrol(client, issued.plaintext).json()["policy"]

        for field in CapturePolicy.BEHAVIOURAL_FIELDS:
            if field == "disclosure_text":
                continue
            assert field in document, field

    def test_the_reported_displays_are_stored(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy)

        enrol(client, issued.plaintext)

        device = Device.objects.get(hostname="WS-0001")
        assert len(device.display_topology) == 2
        assert device.display_topology[0]["width"] == 2560

    def test_the_device_takes_the_code_s_policy_not_the_newest(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """A code is a promise about the rules a machine will run under."""
        issued = issue_enrollment_token(organization, policy)
        clone_to_new_version(policy, capture_interval_seconds=30, activate=True)

        document = enrol(client, issued.plaintext).json()["policy"]

        assert document["policy_version"] == policy.version

    def test_the_code_works_without_dashes_or_capitals(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy)

        response = enrol(client, issued.plaintext.lower().replace("-", ""))

        assert response.status_code == 200


class TestEachRefusalIsDistinguishable:
    def test_an_unknown_code(self, client: APIClient) -> None:
        response = enrol(client, "ABCDE-FGHJK-MNPQR-STUVW")

        assert response.status_code == 400
        assert response.json()["code"] == ErrorCode.ENROLLMENT_CODE_UNKNOWN.value

    def test_an_expired_code(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy, lifetime=timedelta(seconds=-1))

        response = enrol(client, issued.plaintext)

        assert response.status_code == 400
        assert response.json()["code"] == ErrorCode.ENROLLMENT_CODE_EXPIRED.value

    def test_a_code_already_used(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy)
        enrol(client, issued.plaintext)

        response = enrol(client, issued.plaintext, machine_fingerprint="fp-0002")

        assert response.status_code == 400
        assert response.json()["code"] == ErrorCode.ENROLLMENT_CODE_USED.value

    def test_a_machine_already_enrolled(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """A conflict with existing state rather than a bad request: the code
        was fine, the machine is already known."""
        first = issue_enrollment_token(organization, policy)
        enrol(client, first.plaintext)
        second = issue_enrollment_token(organization, policy)

        response = enrol(client, second.plaintext)

        assert response.status_code == 409
        assert response.json()["code"] == ErrorCode.DEVICE_ALREADY_ENROLLED.value

    def test_the_four_codes_are_actually_different(self) -> None:
        from apps.devices.views import ENROLLMENT_ERROR_CODES

        assert len(set(ENROLLMENT_ERROR_CODES.values())) == 4


class TestRequestValidation:
    @pytest.mark.parametrize(
        "bad",
        [
            {"hostname": ""},
            {"machine_fingerprint": ""},
            {"device_timezone": "Mars/Olympus"},
            {"display_topology": [{"index": 0, "width": -1, "height": 1080}]},
            {"display_topology": [{"index": 0}]},
        ],
    )
    def test_a_malformed_request_is_refused(
        self,
        client: APIClient,
        organization: Organization,
        policy: CapturePolicy,
        bad: dict[str, Any],
    ) -> None:
        issued = issue_enrollment_token(organization, policy)

        response = enrol(client, issued.plaintext, **bad)

        assert response.status_code == 400
        assert response.json()["code"] == ErrorCode.VALIDATION_ERROR.value

    def test_a_malformed_request_does_not_consume_the_code(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Otherwise a typo in the hostname would waste the code."""
        issued = issue_enrollment_token(organization, policy)

        enrol(client, issued.plaintext, hostname="")

        issued.token.refresh_from_db()
        assert issued.token.is_usable is True

    def test_the_missing_fields_are_named(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        response = client.post(reverse("agent:enroll"), {}, format="json")

        fields = {entry["field"] for entry in response.json()["errors"]}
        assert {"enrollment_code", "hostname", "machine_fingerprint"} <= fields


class TestNoCredentialNeeded:
    def test_enrolment_needs_no_token(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """The device does not exist yet, so there is nothing to authenticate
        with."""
        from apps.devices.views import EnrollView

        assert tuple(EnrollView.authentication_classes) == ()
        assert tuple(EnrollView.permission_classes) == ()

        issued = issue_enrollment_token(organization, policy)
        assert enrol(client, issued.plaintext).status_code == 200

    def test_attempts_are_rate_limited(
        self, client: APIClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The code is the whole credential at this moment, so this is the one
        endpoint where guessing is worth attempting.

        The rate is patched on the throttle rather than in settings, because
        DRF reads its configured rates once when the throttle is constructed
        and would not see a settings override.
        """
        from apps.devices.views import EnrollmentThrottle

        # raising=False because the attribute does not exist until DRF sets it
        # from the configured rates during construction.
        monkeypatch.setattr(EnrollmentThrottle, "rate", "3/min", raising=False)

        statuses = [enrol(client, "ABCDE-FGHJK-MNPQR-STUVW").status_code for _ in range(5)]

        assert 429 in statuses, statuses
        assert statuses.count(429) == 2, statuses

    def test_a_rate_is_configured_for_enrolment(self, settings: Any) -> None:
        """A throttle class with no configured rate silently allows
        everything."""
        assert settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]["enrollment"]
