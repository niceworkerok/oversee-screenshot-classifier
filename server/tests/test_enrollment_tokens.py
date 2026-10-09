"""Issuing and redeeming enrolment tokens.

This is the moment a workstation becomes trusted, so the refusals get as much
attention as the happy path, and each one has to be distinguishable: an
administrator needs to know whether a code was mistyped, has lapsed, or was
used by somebody else.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.utils import timezone

from apps.accounts.models import Role
from apps.accounts.services import create_profile
from apps.audit.models import AuditEvent
from apps.devices.models import Device, DeviceStatus, EnrollmentToken
from apps.devices.services import (
    TOKEN_ALPHABET,
    DeviceAlreadyEnrolledError,
    EnrollmentError,
    TokenAlreadyUsedError,
    TokenExpiredError,
    TokenNotFoundError,
    consume_token,
    generate_token_plaintext,
    hash_token,
    issue_enrollment_token,
    normalize_token,
)
from apps.org.models import CapturePolicy, Organization
from apps.org.services import clone_to_new_version, create_policy

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

pytestmark = pytest.mark.django_db


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme Logistics", slug="acme")


@pytest.fixture
def policy(organization: Organization) -> CapturePolicy:
    return create_policy(organization, disclosure_text=DISCLOSURE, activate=True)


def enrol(plaintext: str, **overrides: object) -> Device:
    defaults: dict[str, object] = {
        "hostname": "WS-0001",
        "machine_fingerprint": "fp-0001",
        "os_version": "Windows 11 24H2",
        "agent_version": "0.1.0",
    }
    defaults.update(overrides)
    return consume_token(plaintext, **defaults)  # type: ignore[arg-type]


class TestTokenFormat:
    def test_the_code_is_grouped_for_reading_aloud(self) -> None:
        plaintext = generate_token_plaintext()

        assert plaintext.count("-") == 3
        assert all(len(group) == 5 for group in plaintext.split("-"))

    def test_ambiguous_characters_are_never_used(self) -> None:
        """Someone reads this off a screen and types it into a dialog, so a
        character that could be misread costs a support call."""
        for forbidden in "O0IL1":
            assert forbidden not in TOKEN_ALPHABET

        codes = "".join(generate_token_plaintext() for _ in range(200)).replace("-", "")
        assert set(codes) <= set(TOKEN_ALPHABET)

    def test_codes_do_not_repeat(self) -> None:
        codes = {generate_token_plaintext() for _ in range(1000)}

        assert len(codes) == 1000


class TestNormalization:
    @pytest.mark.parametrize(
        "typed",
        [
            "ABCDE-FGHJK-MNPQR-STUVW",
            "abcde-fghjk-mnpqr-stuvw",
            "ABCDEFGHJKMNPQRSTUVW",
            "ABCDE FGHJK MNPQR STUVW",
            "  abcde-fghjk-mnpqr-stuvw  ",
        ],
    )
    def test_cosmetic_differences_are_ignored(self, typed: str) -> None:
        """Dashes, spacing and case are presentation, so typing the code
        without them should still enrol."""
        assert normalize_token(typed) == "ABCDEFGHJKMNPQRSTUVW"

    def test_a_typed_code_matches_its_digest_in_any_form(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy)

        assert hash_token(issued.plaintext.lower().replace("-", "")) == issued.token.token_hash


class TestIssuing:
    def test_the_plaintext_is_returned_but_never_stored(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy)

        stored = EnrollmentToken.objects.get(pk=issued.token.pk)
        assert issued.plaintext
        assert issued.plaintext not in str(stored.__dict__)
        assert stored.token_hash == hash_token(issued.plaintext)

    def test_a_token_expires_in_two_days_by_default(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """A code forwarded on in an email should not still work months
        later."""
        issued = issue_enrollment_token(organization, policy)

        remaining = issued.token.expires_at - timezone.now()
        assert timedelta(hours=47) < remaining <= timedelta(hours=48)

    def test_the_lifetime_can_be_shortened(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy, lifetime=timedelta(minutes=30))

        assert issued.token.expires_at - timezone.now() <= timedelta(minutes=30)

    def test_issuing_is_recorded_with_who_and_why(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        admin = create_profile(
            User.objects.create_user(username="morgan", password="unused"),
            organization,
            Role.ADMIN,
        )

        issue_enrollment_token(organization, policy, created_by=admin, note="Dana's laptop")

        event = AuditEvent.objects.filter(action="enrollment_token.issued").first()
        assert event is not None
        assert event.detail["note"] == "Dana's laptop"
        assert event.detail["policy_version"] == policy.version

    def test_the_plaintext_is_not_written_to_the_audit_row(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy)

        event = AuditEvent.objects.filter(action="enrollment_token.issued").first()
        assert event is not None
        assert issued.plaintext not in str(event.detail)


class TestSuccessfulEnrolment:
    def test_a_device_is_created(self, organization: Organization, policy: CapturePolicy) -> None:
        issued = issue_enrollment_token(organization, policy)

        device = enrol(issued.plaintext)

        assert device.hostname == "WS-0001"
        assert device.organization == organization

    def test_the_device_waits_for_consent(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Enrolment does not start monitoring. The monitored person has to
        acknowledge the disclosure first (specs/constitution.md P1)."""
        issued = issue_enrollment_token(organization, policy)

        device = enrol(issued.plaintext)

        assert device.status == DeviceStatus.PENDING_CONSENT
        assert device.may_capture is False

    def test_the_device_takes_the_policy_the_token_carried(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """A token is a promise about the rules a machine will be monitored
        under, and that must not change between issuing and redeeming."""
        issued = issue_enrollment_token(organization, policy)
        newer = clone_to_new_version(policy, capture_interval_seconds=30, activate=True)

        device = enrol(issued.plaintext)

        assert device.policy == policy
        assert device.policy != newer

    def test_the_token_is_marked_used_and_names_the_device(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy)

        device = enrol(issued.plaintext)

        issued.token.refresh_from_db()
        assert issued.token.is_consumed
        assert issued.token.consumed_by_device == device

    def test_enrolment_is_recorded(self, organization: Organization, policy: CapturePolicy) -> None:
        issued = issue_enrollment_token(organization, policy)

        device = enrol(issued.plaintext)

        event = AuditEvent.objects.filter(action="device.enrolled").first()
        assert event is not None
        assert event.target_id == str(device.pk)
        assert event.detail["hostname"] == "WS-0001"

    def test_display_topology_is_stored(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy)
        topology = [{"index": 0, "width": 1920, "height": 1080, "primary": True}]

        device = enrol(issued.plaintext, display_topology=topology)

        device.refresh_from_db()
        assert device.display_topology == topology


class TestRefusals:
    def test_an_unknown_code_is_refused(self) -> None:
        with pytest.raises(TokenNotFoundError):
            enrol("ABCDE-FGHJK-MNPQR-STUVW")

    def test_an_expired_code_is_refused(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy, lifetime=timedelta(seconds=-1))

        with pytest.raises(TokenExpiredError):
            enrol(issued.plaintext)

    def test_a_used_code_is_refused(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        issued = issue_enrollment_token(organization, policy)
        enrol(issued.plaintext)

        with pytest.raises(TokenAlreadyUsedError):
            enrol(issued.plaintext, machine_fingerprint="fp-0002")

    def test_a_known_machine_is_refused(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Re-enrolment is deliberate, not implicit. Rebinding a known machine
        to whatever policy a found code carries would change monitoring rules
        without an administrator doing it."""
        first = issue_enrollment_token(organization, policy)
        enrol(first.plaintext)
        second = issue_enrollment_token(organization, policy)

        with pytest.raises(DeviceAlreadyEnrolledError) as exc:
            enrol(second.plaintext)

        assert "WS-0001" in str(exc.value)

    def test_each_refusal_is_a_distinct_type(self) -> None:
        """An administrator needs to tell a typo from a code someone else
        used."""
        distinct = {
            TokenNotFoundError,
            TokenExpiredError,
            TokenAlreadyUsedError,
            DeviceAlreadyEnrolledError,
        }

        assert len(distinct) == 4
        assert all(issubclass(error, EnrollmentError) for error in distinct)

    @pytest.mark.parametrize(
        "reason",
        ["token_not_found", "token_expired", "token_already_used", "device_already_enrolled"],
    )
    def test_every_refusal_is_recorded(
        self, organization: Organization, policy: CapturePolicy, reason: str
    ) -> None:
        """A run of these is what guessing a code looks like, and without them
        it would leave no trace."""
        if reason == "token_not_found":
            with pytest.raises(EnrollmentError):
                enrol("ABCDE-FGHJK-MNPQR-STUVW")
        elif reason == "token_expired":
            issued = issue_enrollment_token(organization, policy, lifetime=timedelta(seconds=-1))
            with pytest.raises(EnrollmentError):
                enrol(issued.plaintext)
        elif reason == "token_already_used":
            issued = issue_enrollment_token(organization, policy)
            enrol(issued.plaintext)
            with pytest.raises(EnrollmentError):
                enrol(issued.plaintext, machine_fingerprint="fp-0002")
        else:
            first = issue_enrollment_token(organization, policy)
            enrol(first.plaintext)
            second = issue_enrollment_token(organization, policy)
            with pytest.raises(EnrollmentError):
                enrol(second.plaintext)

        reasons = [
            event.detail["reason"]
            for event in AuditEvent.objects.filter(action="enrollment.failed")
        ]
        assert reason in reasons

    def test_a_refusal_leaves_no_device_behind(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Everything happens in one transaction, so a code that turns out to
        be used does not leave a half-enrolled machine."""
        issued = issue_enrollment_token(organization, policy, lifetime=timedelta(seconds=-1))

        with pytest.raises(TokenExpiredError):
            enrol(issued.plaintext)

        assert Device.objects.count() == 0

    def test_a_token_from_another_organization_enrols_into_that_one(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        """The token decides the organization, so a code cannot be used to
        plant a device somewhere it was not issued for."""
        other = Organization.objects.create(name="Beta", slug="beta")
        other_policy = create_policy(other, disclosure_text=DISCLOSURE, activate=True)
        issued = issue_enrollment_token(other, other_policy)

        device = enrol(issued.plaintext)

        assert device.organization == other
