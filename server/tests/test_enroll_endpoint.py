"""Enrolling a workstation over HTTP.

The refusals matter as much as the happy path, and each has to be
distinguishable: an administrator helping someone enrol needs to tell a typo
from a code that has lapsed from one somebody else already used.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.core.cache import cache
from django.urls import reverse
from rest_framework.test import APIClient

from apps.common.errors import ErrorCode
from apps.devices.models import Device, DeviceStatus
from apps.org.models import CapturePolicy, Organization
from apps.org.services import clone_to_new_version, create_policy, set_enrollment_key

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
        "enrollment_key": code,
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


class _Key:
    """So the tests below still read `issued.plaintext`.

    The shared key is a bare string where a single-use token was an object.
    Wrapping it keeps thirty call sites unchanged and keeps the diff about
    the behaviour rather than about punctuation.
    """

    def __init__(self, plaintext: str) -> None:
        self.plaintext = plaintext


def enrol(client: APIClient, code: str, **overrides: Any) -> Any:
    return client.post(reverse("agent:enroll"), payload(code, **overrides), format="json")


class TestSuccessfulEnrolment:
    def test_a_device_is_created(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = _Key(set_enrollment_key(organization))

        response = enrol(client, issued.plaintext)

        assert response.status_code == 200
        assert Device.objects.filter(hostname="WS-0001").exists()

    def test_the_device_token_is_returned(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = _Key(set_enrollment_key(organization))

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
        issued = _Key(set_enrollment_key(organization))

        body = enrol(client, issued.plaintext).json()

        assert body["device_status"] == DeviceStatus.PENDING_CONSENT

    def test_the_policy_comes_back_with_the_disclosure_to_show(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """The agent cannot show a notice it has not been given."""
        issued = _Key(set_enrollment_key(organization))

        document = enrol(client, issued.plaintext).json()["policy"]

        assert document["disclosure_text"] == DISCLOSURE
        assert document["disclosure_sha256"] == policy.disclosure_sha256
        assert document["policy_version"] == policy.version

    def test_the_policy_carries_every_value_the_agent_needs(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """An agent holds no defaults of its own: one that invented a capture
        interval would be monitoring on terms nobody approved (FR-L1)."""
        issued = _Key(set_enrollment_key(organization))

        document = enrol(client, issued.plaintext).json()["policy"]

        for field in CapturePolicy.BEHAVIOURAL_FIELDS:
            if field == "disclosure_text":
                continue
            assert field in document, field

    def test_the_reported_displays_are_stored(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = _Key(set_enrollment_key(organization))

        enrol(client, issued.plaintext)

        device = Device.objects.get(hostname="WS-0001")
        assert len(device.display_topology) == 2
        assert device.display_topology[0]["width"] == 2560

    def test_the_device_takes_whichever_policy_is_active(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """A single-use code carried a policy, so it was a promise about the
        rules that machine would run under. A standing key carries nothing, so
        a machine joins on whatever is in force when it joins — which is also
        what happens to every device at the next policy poll anyway.
        """
        key = set_enrollment_key(organization)
        newer = clone_to_new_version(policy, capture_interval_seconds=30, activate=True)

        document = enrol(client, key).json()["policy"]

        assert document["policy_version"] == newer.version


class TestRefusals:
    """One refusal where there were four.

    Single-use codes could be unknown, expired, already used, or for a machine
    already enrolled, and each needed its own code because the person's next
    action differed. A shared key is either right or wrong, and the only
    action is for an administrator to fix a configuration file.
    """

    def test_an_unknown_key(self, client: APIClient) -> None:
        response = enrol(client, "not-a-real-key")

        assert response.status_code == 400
        assert response.json()["code"] == ErrorCode.ENROLLMENT_KEY_INVALID.value

    def test_an_organization_with_no_key_set_admits_nobody(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """The blank default must not match a blank key.

        An empty string hashed is still a hash, so a lookup that did not
        exclude unset keys would let an agent sending nothing enrol.
        """
        response = enrol(client, "")

        assert response.status_code == 400
        assert Device.objects.count() == 0

    def test_a_rotated_key_stops_admitting_the_old_one(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Rotation is the only way to withdraw a key, so it has to work."""
        old = set_enrollment_key(organization)
        set_enrollment_key(organization)

        response = enrol(client, old)

        assert response.status_code == 400
        assert response.json()["code"] == ErrorCode.ENROLLMENT_KEY_INVALID.value


class TestTheSameMachineTwice:
    def test_a_known_machine_is_re_enrolled_rather_than_refused(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """An agent reinstalled, or its local credentials cleared.

        Refusing meant an administrator had to delete the device first, for no
        gain: the fingerprint says it is the same machine, and its history
        belongs to it.
        """
        key = set_enrollment_key(organization)
        first = enrol(client, key).json()

        second = enrol(client, key).json()

        assert second["device_id"] == first["device_id"]
        assert Device.objects.count() == 1

    def test_re_enrolling_issues_a_new_token_and_kills_the_old_one(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        key = set_enrollment_key(organization)
        first = enrol(client, key).json()["device_token"]

        second = enrol(client, key).json()["device_token"]

        assert first != second

        device = Device.objects.get()
        live = device.credentials.filter(revoked_at__isnull=True)
        assert live.count() == 1

    def test_re_enrolling_asks_for_consent_again(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """The person in front of the machine may not be the person who
        accepted last time (specs/constitution.md P1)."""
        key = set_enrollment_key(organization)
        enrol(client, key)
        Device.objects.update(status=DeviceStatus.ACTIVE)

        body = enrol(client, key).json()

        assert body["device_status"] == DeviceStatus.PENDING_CONSENT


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
        issued = _Key(set_enrollment_key(organization))

        response = enrol(client, issued.plaintext, **bad)

        assert response.status_code == 400
        assert response.json()["code"] == ErrorCode.VALIDATION_ERROR.value

    def test_the_missing_fields_are_named(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        response = client.post(reverse("agent:enroll"), {}, format="json")

        fields = {entry["field"] for entry in response.json()["errors"]}
        assert {"enrollment_key", "hostname", "machine_fingerprint"} <= fields


class TestNoCredentialNeeded:
    def test_enrolment_needs_no_token(
        self, client: APIClient, organization: Organization, policy: CapturePolicy
    ) -> None:
        """The device does not exist yet, so there is nothing to authenticate
        with."""
        from apps.devices.views import EnrollView

        assert tuple(EnrollView.authentication_classes) == ()
        assert tuple(EnrollView.permission_classes) == ()

        issued = _Key(set_enrollment_key(organization))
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
