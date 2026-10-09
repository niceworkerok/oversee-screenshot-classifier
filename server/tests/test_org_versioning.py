"""How policy versions are created, cloned, activated and frozen.

Freezing gets the most attention. A policy version that agents are using is
evidence: weeks later someone reviews a screenshot and asks what the rules
were when it was taken, and there has to be one answer. If a version could be
edited in place, a policy could be tightened retroactively and the captures
would silently misrepresent the rules that produced them.
"""

from __future__ import annotations

import pytest

from apps.devices.models import Device
from apps.org.models import CapturePolicy, Organization, PolicyImmutableError
from apps.org.services import (
    NoActivePolicyError,
    activate_policy,
    active_policy_for,
    clone_to_new_version,
    create_policy,
    next_version_for,
)

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

pytestmark = pytest.mark.django_db


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme Logistics", slug="acme")


@pytest.fixture
def policy(organization: Organization) -> CapturePolicy:
    return create_policy(organization, disclosure_text=DISCLOSURE, activate=True)


@pytest.fixture
def referenced(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every policy look as though an agent already uses it.

    A shortcut for the cases that only care how the guard behaves once it
    trips, so they need no device of their own. Two tests below use a real
    enrolled device to prove the condition is detected for real.
    """
    monkeypatch.setattr(CapturePolicy, "is_referenced", property(lambda self: True))


class TestVersionNumbering:
    def test_first_version_is_one(self, organization: Organization) -> None:
        assert create_policy(organization, disclosure_text=DISCLOSURE).version == 1

    def test_versions_increment(self, organization: Organization) -> None:
        create_policy(organization, disclosure_text=DISCLOSURE)
        second = create_policy(organization, disclosure_text=DISCLOSURE)

        assert second.version == 2
        assert next_version_for(organization) == 3

    def test_numbering_is_per_organization(self, organization: Organization) -> None:
        """One tenant's history is not shifted by another's."""
        other = Organization.objects.create(name="Beta", slug="beta")

        create_policy(organization, disclosure_text=DISCLOSURE)
        create_policy(organization, disclosure_text=DISCLOSURE)

        assert create_policy(other, disclosure_text=DISCLOSURE).version == 1

    def test_a_new_policy_starts_inactive_unless_asked(self, organization: Organization) -> None:
        assert create_policy(organization, disclosure_text=DISCLOSURE).is_active is False

    def test_create_can_activate_in_one_call(self, organization: Organization) -> None:
        assert create_policy(organization, disclosure_text=DISCLOSURE, activate=True).is_active

    def test_create_validates_its_overrides(self, organization: Organization) -> None:
        from django.core.exceptions import ValidationError

        with pytest.raises(ValidationError):
            create_policy(organization, disclosure_text=DISCLOSURE, capture_interval_seconds=1)


class TestActivation:
    def test_activating_deactivates_the_previous_version(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        second = clone_to_new_version(policy)

        activate_policy(second)

        policy.refresh_from_db()
        assert not policy.is_active
        assert CapturePolicy.objects.filter(organization=organization, is_active=True).count() == 1

    def test_activating_twice_is_harmless(self, policy: CapturePolicy) -> None:
        activate_policy(policy)
        activate_policy(policy)

        policy.refresh_from_db()
        assert policy.is_active

    def test_a_referenced_version_can_still_be_activated(
        self, policy: CapturePolicy, referenced: None
    ) -> None:
        """Retiring or restoring a version must stay possible; only the rules
        themselves are frozen."""
        second = CapturePolicy.objects.create(
            organization=policy.organization, version=99, disclosure_text=DISCLOSURE
        )

        activate_policy(second)

        policy.refresh_from_db()
        assert second.is_active
        assert not policy.is_active


class TestActivePolicyLookup:
    def test_returns_the_active_version(self, policy: CapturePolicy) -> None:
        assert active_policy_for(policy.organization) == policy

    def test_raises_when_there_is_none(self, organization: Organization) -> None:
        """An agent must never invent its own settings, so the absence of a
        policy is an error rather than a default."""
        with pytest.raises(NoActivePolicyError):
            active_policy_for(organization)

    def test_ignores_another_organizations_policy(
        self, organization: Organization, policy: CapturePolicy
    ) -> None:
        other = Organization.objects.create(name="Beta", slug="beta")

        with pytest.raises(NoActivePolicyError):
            active_policy_for(other)


class TestFreezing:
    def test_an_unreferenced_version_can_still_be_edited(self, policy: CapturePolicy) -> None:
        """Before anything depends on it, a draft is just a draft."""
        policy.capture_interval_seconds = 240
        policy.save()

        policy.refresh_from_db()
        assert policy.capture_interval_seconds == 240

    def test_a_policy_an_agent_runs_is_frozen_for_real(self, policy: CapturePolicy) -> None:
        """The guard with a genuine relation rather than a forced one.

        is_referenced scans reverse relations, so enrolling a device locks its
        policy version without the policy model knowing devices exist.
        """
        Device.objects.create(
            organization=policy.organization,
            policy=policy,
            hostname="WS-0001",
            machine_fingerprint="fp-0001",
        )

        assert policy.is_referenced is True

        policy.capture_interval_seconds = 600
        with pytest.raises(PolicyImmutableError):
            policy.save()

    def test_a_policy_no_device_uses_is_not_frozen(
        self, policy: CapturePolicy, organization: Organization
    ) -> None:
        other = clone_to_new_version(policy)
        Device.objects.create(
            organization=organization,
            policy=policy,
            hostname="WS-0001",
            machine_fingerprint="fp-0001",
        )

        other.capture_interval_seconds = 600
        other.save()

        other.refresh_from_db()
        assert other.capture_interval_seconds == 600

    def test_a_referenced_version_refuses_a_behavioural_change(
        self, policy: CapturePolicy, referenced: None
    ) -> None:
        policy.capture_interval_seconds = 600

        with pytest.raises(PolicyImmutableError):
            policy.save()

    def test_the_error_names_the_fields_and_suggests_cloning(
        self, policy: CapturePolicy, referenced: None
    ) -> None:
        policy.capture_interval_seconds = 600
        policy.webp_quality = 55

        with pytest.raises(PolicyImmutableError) as exc:
            policy.save()

        message = str(exc.value)
        assert "capture_interval_seconds" in message
        assert "webp_quality" in message
        assert "Clone" in message

    def test_a_referenced_version_can_still_be_deactivated(
        self, policy: CapturePolicy, referenced: None
    ) -> None:
        policy.is_active = False
        policy.save()

        policy.refresh_from_db()
        assert not policy.is_active

    def test_changed_fields_reports_exactly_what_differs(self, policy: CapturePolicy) -> None:
        policy.capture_interval_seconds = 300
        policy.webp_quality = 80

        assert sorted(policy.changed_behavioural_fields()) == [
            "capture_interval_seconds",
            "webp_quality",
        ]

    def test_non_behavioural_changes_are_not_reported(self, policy: CapturePolicy) -> None:
        policy.is_active = not policy.is_active

        assert policy.changed_behavioural_fields() == []

    def test_an_unsaved_policy_has_nothing_to_compare(self, organization: Organization) -> None:
        unsaved = CapturePolicy(organization=organization, version=1, disclosure_text=DISCLOSURE)

        assert unsaved.changed_behavioural_fields() == []
        assert unsaved.is_referenced is False

    def test_disclosure_text_is_frozen_too(self, policy: CapturePolicy, referenced: None) -> None:
        """Changing the wording under a version would misrepresent what was
        acknowledged (specs/constitution.md P1)."""
        policy.disclosure_text = "Totally different wording."

        with pytest.raises(PolicyImmutableError):
            policy.save()


class TestCloning:
    def test_clone_copies_every_behavioural_field(self, policy: CapturePolicy) -> None:
        policy.capture_interval_seconds = 600
        policy.blocked_processes = ["keepass.exe"]
        policy.blocked_title_patterns = [r"(?i)online banking"]
        policy.save()

        clone = clone_to_new_version(policy)

        for field in CapturePolicy.BEHAVIOURAL_FIELDS:
            assert getattr(clone, field) == getattr(policy, field), field

    def test_clone_takes_the_next_version_and_starts_inactive(self, policy: CapturePolicy) -> None:
        clone = clone_to_new_version(policy)

        assert clone.version == policy.version + 1
        assert not clone.is_active

    def test_clone_leaves_the_original_untouched(self, policy: CapturePolicy) -> None:
        before = policy.capture_interval_seconds

        clone_to_new_version(policy, capture_interval_seconds=900)

        policy.refresh_from_db()
        assert policy.capture_interval_seconds == before

    def test_overrides_are_applied_to_the_clone(self, policy: CapturePolicy) -> None:
        clone = clone_to_new_version(policy, retention_days=7, webp_quality=60)

        assert clone.retention_days == 7
        assert clone.webp_quality == 60

    def test_clone_validates_its_overrides(self, policy: CapturePolicy) -> None:
        from django.core.exceptions import ValidationError

        with pytest.raises(ValidationError):
            clone_to_new_version(policy, capture_interval_seconds=1)

    def test_clone_can_be_activated_in_one_call(self, policy: CapturePolicy) -> None:
        clone = clone_to_new_version(policy, activate=True)

        policy.refresh_from_db()
        assert clone.is_active
        assert not policy.is_active

    def test_cloning_is_how_a_frozen_version_gets_edited(
        self, policy: CapturePolicy, referenced: None
    ) -> None:
        """The whole point of the guard: the change is still possible, it just
        has to land in a new version."""
        clone = clone_to_new_version(policy, capture_interval_seconds=600)

        assert clone.capture_interval_seconds == 600
        policy.refresh_from_db()
        assert policy.capture_interval_seconds != 600
