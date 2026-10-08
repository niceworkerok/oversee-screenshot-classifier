"""What a capture policy is, and what makes one valid.

Validation gets close attention because a policy is the whole behavioural
contract for every agent. A bad value here does not fail loudly on the server;
it goes out to workstations and quietly changes what gets captured.

How versions are created, cloned and frozen is tested separately.
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest
from django.core.exceptions import ValidationError
from django.db.utils import IntegrityError

from apps.org.models import (
    DEFAULT_CAPTURE_INTERVAL_SECONDS,
    CapturePolicy,
    Organization,
    validate_process_names,
    validate_title_patterns,
)

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

pytestmark = pytest.mark.django_db


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme Logistics", slug="acme")


def make_policy(organization: Organization, **overrides: Any) -> CapturePolicy:
    """Build an unsaved policy, validating it the way a caller would."""
    policy = CapturePolicy(
        organization=organization,
        version=overrides.pop("version", 1),
        disclosure_text=overrides.pop("disclosure_text", DISCLOSURE),
        **overrides,
    )
    policy.full_clean()
    policy.save()
    return policy


class TestOrganization:
    def test_slug_is_unique(self, organization: Organization) -> None:
        with pytest.raises(IntegrityError):
            Organization.objects.create(name="Another", slug=organization.slug)

    def test_str_is_the_name(self, organization: Organization) -> None:
        assert str(organization) == "Acme Logistics"


class TestDefaults:
    def test_defaults_match_the_design_document(self, organization: Organization) -> None:
        policy = make_policy(organization)

        assert policy.capture_interval_seconds == DEFAULT_CAPTURE_INTERVAL_SECONDS == 180
        assert policy.idle_threshold_seconds == 300
        assert policy.keyframe_interval_seconds == 1800
        assert policy.retention_days == 30
        assert policy.webp_quality == 70
        assert policy.image_long_edge_px == 1920
        assert policy.heartbeat_interval_seconds == 60
        assert policy.policy_poll_interval_seconds == 300

    def test_blocklists_start_empty(self, organization: Organization) -> None:
        policy = make_policy(organization)

        assert policy.blocked_processes == []
        assert policy.blocked_title_patterns == []

    def test_a_new_policy_is_not_active(self, organization: Organization) -> None:
        """Activation is a separate, deliberate act."""
        assert make_policy(organization).is_active is False


class TestDisclosureIsRequired:
    def test_blank_disclosure_fails_validation(self, organization: Organization) -> None:
        """Capture may not begin before the monitored person has been told what
        is collected (specs/constitution.md P1)."""
        with pytest.raises(ValidationError) as exc:
            make_policy(organization, disclosure_text="   ")

        assert "disclosure_text" in exc.value.message_dict

    def test_empty_disclosure_is_refused_by_the_database_too(
        self, organization: Organization
    ) -> None:
        """Belt and braces: bypassing validation in a shell must still fail."""
        with pytest.raises(IntegrityError):
            CapturePolicy.objects.create(organization=organization, version=99, disclosure_text="")


class TestUniqueness:
    def test_a_version_number_is_unique_per_organization(self, organization: Organization) -> None:
        make_policy(organization, version=1)

        with pytest.raises(IntegrityError):
            CapturePolicy.objects.create(
                organization=organization, version=1, disclosure_text=DISCLOSURE
            )

    def test_two_organizations_may_both_have_version_one(self, organization: Organization) -> None:
        other = Organization.objects.create(name="Beta", slug="beta")

        make_policy(organization, version=1)
        make_policy(other, version=1)

        assert CapturePolicy.objects.filter(version=1).count() == 2

    def test_only_one_policy_may_be_active_per_organization(
        self, organization: Organization
    ) -> None:
        make_policy(organization, version=1, is_active=True)

        with pytest.raises(IntegrityError):
            CapturePolicy.objects.create(
                organization=organization,
                version=2,
                is_active=True,
                disclosure_text=DISCLOSURE,
            )


class TestDisclosureDigest:
    def test_digest_matches_the_text(self, organization: Organization) -> None:
        policy = make_policy(organization)
        expected = hashlib.sha256(DISCLOSURE.encode("utf-8")).hexdigest()

        assert policy.disclosure_sha256 == expected

    def test_digest_changes_with_the_text(self, organization: Organization) -> None:
        policy = make_policy(organization)
        before = policy.disclosure_sha256

        policy.disclosure_text = DISCLOSURE + " Reviewed by your manager."

        assert policy.disclosure_sha256 != before

    def test_digest_is_not_a_stored_field(self) -> None:
        """Computed, so there is no second copy to fall out of step with the
        wording someone actually agreed to."""
        assert "disclosure_sha256" not in {f.name for f in CapturePolicy._meta.fields}


class TestCrossFieldValidation:
    def test_capture_gap_cannot_exceed_the_interval(self, organization: Organization) -> None:
        """Otherwise an activity-triggered capture could never happen."""
        with pytest.raises(ValidationError) as exc:
            make_policy(
                organization,
                capture_interval_seconds=60,
                min_capture_gap_seconds=120,
            )

        assert "min_capture_gap_seconds" in exc.value.message_dict

    def test_keyframe_interval_cannot_be_shorter_than_the_interval(
        self, organization: Organization
    ) -> None:
        with pytest.raises(ValidationError) as exc:
            make_policy(
                organization,
                capture_interval_seconds=600,
                keyframe_interval_seconds=300,
            )

        assert "keyframe_interval_seconds" in exc.value.message_dict

    def test_a_single_pause_cannot_exceed_the_daily_budget(
        self, organization: Organization
    ) -> None:
        with pytest.raises(ValidationError) as exc:
            make_policy(
                organization,
                pause_max_minutes=120,
                pause_daily_budget_minutes=60,
            )

        assert "pause_max_minutes" in exc.value.message_dict

    def test_a_zero_budget_disables_pausing_without_tripping_the_check(
        self, organization: Organization
    ) -> None:
        policy = make_policy(organization, pause_max_minutes=15, pause_daily_budget_minutes=0)

        assert policy.pause_daily_budget_minutes == 0


class TestFieldRanges:
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("capture_interval_seconds", 10),
            ("capture_interval_seconds", 7200),
            ("interval_jitter_pct", 80),
            ("min_capture_gap_seconds", 1),
            ("idle_threshold_seconds", 10),
            ("idle_threshold_seconds", 99999),
            ("webp_quality", 0),
            ("webp_quality", 101),
            ("image_long_edge_px", 100),
            ("image_long_edge_px", 99999),
            ("phash_dedup_distance", 20),
            ("max_image_bytes", 10),
            ("max_spool_mb", 1),
            ("heartbeat_interval_seconds", 1),
            ("policy_poll_interval_seconds", 1),
            ("pause_max_minutes", 0),
        ],
    )
    def test_out_of_range_values_are_refused(
        self, organization: Organization, field: str, value: int
    ) -> None:
        overrides: dict[str, Any] = {field: value}

        with pytest.raises(ValidationError) as exc:
            make_policy(organization, **overrides)

        assert field in exc.value.message_dict

    def test_unlimited_upload_is_expressed_as_zero(self, organization: Organization) -> None:
        assert make_policy(organization, max_upload_kbps=0).max_upload_kbps == 0


class TestProcessBlocklistValidation:
    def test_valid_process_names_pass(self) -> None:
        validate_process_names(["keepass.exe", "1password.exe"])

    def test_an_empty_list_is_valid(self) -> None:
        validate_process_names([])

    @pytest.mark.parametrize(
        "value",
        [
            "keepass.exe",
            [""],
            ["   "],
            [123],
            [r"C:\Program Files\KeePass\KeePass.exe"],
            ["/usr/bin/pass"],
        ],
    )
    def test_bad_process_lists_are_refused(self, value: object) -> None:
        with pytest.raises(ValidationError):
            validate_process_names(value)


class TestTitlePatternValidation:
    def test_valid_patterns_pass(self) -> None:
        validate_title_patterns([r"(?i)online banking", r"NHS.*login"])

    @pytest.mark.parametrize(
        "value",
        [
            "not-a-list",
            [""],
            [r"unbalanced ("],
            [r"[a-"],
            ["x" * 201],
        ],
    )
    def test_bad_pattern_lists_are_refused(self, value: object) -> None:
        with pytest.raises(ValidationError):
            validate_title_patterns(value)

    def test_a_broken_pattern_is_caught_at_configuration_time(
        self, organization: Organization
    ) -> None:
        """Otherwise the pattern silently matches nothing on every workstation
        and the sensitive window gets captured anyway."""
        with pytest.raises(ValidationError) as exc:
            make_policy(organization, blocked_title_patterns=[r"bank("])

        assert "blocked_title_patterns" in exc.value.message_dict
