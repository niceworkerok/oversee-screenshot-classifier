"""The admin site, exercised through real requests.

Two things matter most. An administrator must be able to run the system from a
browser — create an organization, a policy and an enrolment code — because
needing a Python shell for that is not a usable product. And the admin site
must never become a second, unaudited way to look at a screenshot.
"""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Role
from apps.accounts.services import create_profile, is_admin
from apps.audit.models import AuditEvent
from apps.devices.models import Device, DeviceCredential, DeviceStatus, EnrollmentToken
from apps.devices.services import hash_token, issue_enrollment_token
from apps.org.models import CapturePolicy, Organization
from apps.org.services import create_policy

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."
PASSWORD = "admin-password-for-tests"

pytestmark = pytest.mark.django_db


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme Logistics", slug="acme")


@pytest.fixture
def policy(organization: Organization) -> CapturePolicy:
    return create_policy(organization, disclosure_text=DISCLOSURE, activate=True)


@pytest.fixture
def admin_client_logged_in(organization: Organization) -> Client:
    account = User.objects.create_user(
        username="morgan", password=PASSWORD, is_staff=True, is_superuser=True
    )
    create_profile(account, organization, Role.ADMIN)
    client = Client()
    client.force_login(account)
    return client


class TestAdministratorCanRunTheSystem:
    @pytest.mark.parametrize(
        "route",
        [
            "admin:org_organization_changelist",
            "admin:org_capturepolicy_changelist",
            "admin:devices_device_changelist",
            "admin:devices_enrollmenttoken_changelist",
            "admin:accounts_userprofile_changelist",
            "admin:audit_auditevent_changelist",
        ],
    )
    def test_every_configuration_screen_is_reachable(
        self, admin_client_logged_in: Client, route: str
    ) -> None:
        """Checked by route rather than by matching the displayed label, which
        is generated from the model name and is not ours to assert on."""
        response = admin_client_logged_in.get(reverse(route))

        assert response.status_code == 200

    def test_the_index_links_to_the_configuration_screens(
        self, admin_client_logged_in: Client
    ) -> None:
        response = admin_client_logged_in.get(reverse("admin:index"))

        body = response.content.decode()
        assert response.status_code == 200
        for route in ("org/organization/", "org/capturepolicy/", "devices/device/"):
            assert route in body, route

    def test_an_organization_can_be_created_in_the_browser(
        self, admin_client_logged_in: Client
    ) -> None:
        response = admin_client_logged_in.post(
            reverse("admin:org_organization_add"),
            {"name": "Beta Works", "slug": "beta"},
            follow=True,
        )

        assert response.status_code == 200
        assert Organization.objects.filter(slug="beta").exists()

    def test_a_policy_can_be_created_in_the_browser(
        self, admin_client_logged_in: Client, organization: Organization
    ) -> None:
        """Version numbering is filled in by the server, not typed by hand."""
        response = admin_client_logged_in.post(
            reverse("admin:org_capturepolicy_add"),
            {
                "organization": organization.pk,
                "disclosure_text": DISCLOSURE,
                "capture_interval_seconds": 60,
                "interval_jitter_pct": 15,
                "min_capture_gap_seconds": 30,
                "idle_threshold_seconds": 300,
                "keyframe_interval_seconds": 1800,
                "phash_dedup_distance": 3,
                "image_long_edge_px": 1920,
                "webp_quality": 70,
                "max_image_bytes": 1500000,
                "max_spool_mb": 2048,
                "max_upload_kbps": 512,
                "heartbeat_interval_seconds": 60,
                "policy_poll_interval_seconds": 300,
                "pause_max_minutes": 15,
                "pause_daily_budget_minutes": 60,
                "retention_days": 30,
                "blocked_processes": "[]",
                "blocked_title_patterns": "[]",
            },
            follow=True,
        )

        assert response.status_code == 200
        created = CapturePolicy.objects.filter(organization=organization).order_by("-version")
        assert created.first() is not None
        assert created.first().version >= 1  # type: ignore[union-attr]


class TestEnrolmentCodeIsShownOnce:
    def test_creating_a_token_shows_the_code_and_stores_only_a_digest(
        self, admin_client_logged_in: Client, organization: Organization, policy: CapturePolicy
    ) -> None:
        response = admin_client_logged_in.post(
            reverse("admin:devices_enrollmenttoken_add"),
            {
                "organization": organization.pk,
                "policy": policy.pk,
                "note": "Dana's laptop",
                "lifetime_hours": 48,
            },
            follow=True,
        )

        body = response.content.decode()
        match = re.search(r"Enrolment code: ([A-Z0-9-]{20,})", body)
        assert match, f"no code in the response: {body[:400]}"

        plaintext = match.group(1)
        token = EnrollmentToken.objects.get(organization=organization)
        assert token.token_hash == hash_token(plaintext)
        assert plaintext not in str(token.__dict__)

    def test_the_code_is_not_shown_again_on_the_change_page(
        self, admin_client_logged_in: Client, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Only a digest is kept, so there is nothing left to show."""
        issued = issue_enrollment_token(organization, policy)

        response = admin_client_logged_in.get(
            reverse("admin:devices_enrollmenttoken_change", args=[issued.token.pk])
        )

        assert issued.plaintext not in response.content.decode()

    def test_issuing_is_attributed_to_the_administrator(
        self, admin_client_logged_in: Client, organization: Organization, policy: CapturePolicy
    ) -> None:
        admin_client_logged_in.post(
            reverse("admin:devices_enrollmenttoken_add"),
            {
                "organization": organization.pk,
                "policy": policy.pk,
                "note": "",
                "lifetime_hours": 24,
            },
            follow=True,
        )

        event = AuditEvent.objects.filter(action="enrollment_token.issued").first()
        assert event is not None
        assert "morgan" in event.actor_label


class TestDeviceActions:
    def make_device(self, organization: Organization, policy: CapturePolicy) -> Device:
        return Device.objects.create(
            organization=organization,
            policy=policy,
            hostname="WS-0001",
            machine_fingerprint="fp-0001",
            status=DeviceStatus.ACTIVE,
        )

    def test_revoking_from_the_admin_site_withdraws_the_device(
        self, admin_client_logged_in: Client, organization: Organization, policy: CapturePolicy
    ) -> None:
        device = self.make_device(organization, policy)

        admin_client_logged_in.post(
            reverse("admin:devices_device_changelist"),
            {"action": "revoke_selected", "_selected_action": [str(device.pk)]},
            follow=True,
        )

        device.refresh_from_db()
        assert device.status == DeviceStatus.REVOKED
        assert device.revoked_at is not None

    def test_revoking_withdraws_the_credentials_too(
        self, admin_client_logged_in: Client, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Otherwise the device could renew its access token and keep going for
        as long as its refresh credential lasted."""
        device = self.make_device(organization, policy)
        credential = DeviceCredential.objects.create(
            device=device,
            refresh_token_hash="a" * 64,
            expires_at=timezone.now() + timedelta(days=30),
        )

        admin_client_logged_in.post(
            reverse("admin:devices_device_changelist"),
            {"action": "revoke_selected", "_selected_action": [str(device.pk)]},
            follow=True,
        )

        credential.refresh_from_db()
        assert credential.revoked_at is not None
        assert credential.is_usable is False

    def test_revoking_names_the_administrator_who_did_it(
        self, admin_client_logged_in: Client, organization: Organization, policy: CapturePolicy
    ) -> None:
        device = self.make_device(organization, policy)

        admin_client_logged_in.post(
            reverse("admin:devices_device_changelist"),
            {"action": "revoke_selected", "_selected_action": [str(device.pk)]},
            follow=True,
        )

        device.refresh_from_db()
        assert device.revoked_by is not None
        assert device.revoked_by.user.username == "morgan"

    def test_decommissioning_is_a_separate_outcome(
        self, admin_client_logged_in: Client, organization: Organization, policy: CapturePolicy
    ) -> None:
        """Revoking is something done to a device; decommissioning records that
        the agent is gone. The log should say which."""
        device = self.make_device(organization, policy)

        admin_client_logged_in.post(
            reverse("admin:devices_device_changelist"),
            {"action": "decommission_selected", "_selected_action": [str(device.pk)]},
            follow=True,
        )

        device.refresh_from_db()
        assert device.status == DeviceStatus.DECOMMISSIONED
        assert AuditEvent.objects.filter(action="device.decommissioned").exists()


class TestPolicyVersionsAreProtected:
    def test_a_policy_in_use_shows_its_rules_as_read_only(
        self, admin_client_logged_in: Client, organization: Organization, policy: CapturePolicy
    ) -> None:
        """The model refuses the edit, so offering an editable field that will
        raise on save would be worse than showing the truth."""
        Device.objects.create(
            organization=organization,
            policy=policy,
            hostname="WS-0001",
            machine_fingerprint="fp-0001",
        )

        response = admin_client_logged_in.get(
            reverse("admin:org_capturepolicy_change", args=[policy.pk])
        )

        body = response.content.decode()
        assert 'name="capture_interval_seconds"' not in body

    def test_an_unused_policy_is_still_editable(
        self, admin_client_logged_in: Client, policy: CapturePolicy
    ) -> None:
        response = admin_client_logged_in.get(
            reverse("admin:org_capturepolicy_change", args=[policy.pk])
        )

        assert 'name="capture_interval_seconds"' in response.content.decode()

    def test_cloning_creates_the_next_version(
        self, admin_client_logged_in: Client, policy: CapturePolicy
    ) -> None:
        admin_client_logged_in.post(
            reverse("admin:org_capturepolicy_changelist"),
            {"action": "clone_selected", "_selected_action": [str(policy.pk)]},
            follow=True,
        )

        assert CapturePolicy.objects.filter(organization=policy.organization).count() == 2

    def test_activating_more_than_one_version_is_refused(
        self, admin_client_logged_in: Client, policy: CapturePolicy
    ) -> None:
        """An organization has exactly one active policy, so this has to be a
        clear refusal rather than a database error."""
        from apps.org.services import clone_to_new_version

        second = clone_to_new_version(policy)

        response = admin_client_logged_in.post(
            reverse("admin:org_capturepolicy_changelist"),
            {
                "action": "activate_selected",
                "_selected_action": [str(policy.pk), str(second.pk)],
            },
            follow=True,
        )

        assert "exactly one" in response.content.decode()


class TestRoleChangesStayConsistent:
    def test_demoting_through_the_admin_site_closes_the_admin_site(
        self, admin_client_logged_in: Client, organization: Organization
    ) -> None:
        """Saving the role field directly would leave is_staff pointing at the
        old role, so a demoted administrator would keep their access."""
        account = User.objects.create_user(username="dana", password=PASSWORD)
        profile = create_profile(account, organization, Role.ADMIN)
        account.refresh_from_db()
        assert account.is_staff

        admin_client_logged_in.post(
            reverse("admin:accounts_userprofile_change", args=[profile.pk]),
            {
                "user": account.pk,
                "organization": organization.pk,
                "role": Role.SUPERVISOR,
                "display_timezone": "UTC",
            },
            follow=True,
        )

        # Re-read rather than refreshing the object asserted on above, so the
        # stored value is what is checked.
        reloaded = User.objects.get(pk=account.pk)
        assert not reloaded.is_staff
        assert not is_admin(reloaded)


class TestTheAuditLogCannotBeEdited:
    def test_the_audit_log_is_visible(self, admin_client_logged_in: Client) -> None:
        AuditEvent.objects.record("policy.activated")

        response = admin_client_logged_in.get(reverse("admin:audit_auditevent_changelist"))

        assert response.status_code == 200
        assert "policy.activated" in response.content.decode()

    def test_there_is_no_add_page(self, admin_client_logged_in: Client) -> None:
        response = admin_client_logged_in.get(reverse("admin:audit_auditevent_add"))

        assert response.status_code == 403

    def test_a_delete_request_is_refused(self, admin_client_logged_in: Client) -> None:
        event = AuditEvent.objects.record("policy.activated")

        response = admin_client_logged_in.post(
            reverse("admin:audit_auditevent_delete", args=[event.pk]),
            {"post": "yes"},
        )

        assert response.status_code == 403
        assert AuditEvent.objects.filter(pk=event.pk).exists()


class TestNoUnauditedRouteToAnImage:
    def test_no_image_model_is_registered(self) -> None:
        """Every look at a screenshot must go through the dashboard view that
        records it first. A model registered here would be a second, unaudited
        way to see one (specs/constitution.md P2).

        This test is written to keep failing usefully once the capture models
        exist, which is why it matches on name rather than on an import.
        """
        from django.contrib import admin as django_admin

        forbidden = {"screenshot", "liveframe", "imageasset", "captureggroup", "capturegroup"}
        registered = {model._meta.model_name for model in django_admin.site._registry}

        assert not (registered & forbidden), registered & forbidden

    def test_credentials_are_read_only(self, admin_client_logged_in: Client) -> None:
        response = admin_client_logged_in.get(reverse("admin:devices_devicecredential_add"))

        assert response.status_code == 403
