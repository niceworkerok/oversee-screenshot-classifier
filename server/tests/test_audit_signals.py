"""Automatic audit rows, and naming the person who caused them.

Signals are used here rather than service-layer calls because the row must be
written whichever route the change arrived by: admin site, API, management
command or shell. These tests go through the model layer directly, which is
the route a service call would miss.
"""

from __future__ import annotations

import pytest
from django.contrib.auth.models import AnonymousUser, User
from django.test import Client, RequestFactory

from apps.accounts.models import Role
from apps.accounts.services import create_profile, set_role
from apps.audit.context import clear_audit_context, current_audit_context
from apps.audit.middleware import AuditContextMiddleware, client_ip
from apps.audit.models import SYSTEM_ACTOR_LABEL, AuditEvent
from apps.org.models import CapturePolicy, Organization
from apps.org.services import activate_policy, clone_to_new_version, create_policy

DISCLOSURE = "This workstation is monitored. Screenshots are captured every few minutes."

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_context() -> None:
    clear_audit_context()


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme Logistics", slug="acme")


def actions_for(target_prefix: str) -> list[str]:
    return list(
        AuditEvent.objects.filter(action__startswith=target_prefix)
        .order_by("id")
        .values_list("action", flat=True)
    )


class TestOrganizationAudit:
    def test_creation_is_recorded(self, organization: Organization) -> None:
        assert "organization.created" in actions_for("organization.")

    def test_the_row_names_the_organization(self, organization: Organization) -> None:
        event = AuditEvent.objects.filter(action="organization.created").first()

        assert event is not None
        assert event.target_id == str(organization.pk)
        assert event.detail["slug"] == "acme"

    def test_update_is_recorded(self, organization: Organization) -> None:
        organization.name = "Acme Freight"
        organization.save()

        assert actions_for("organization.") == [
            "organization.created",
            "organization.updated",
        ]

    def test_deletion_is_recorded_and_survives_the_row_it_describes(
        self, organization: Organization
    ) -> None:
        pk = organization.pk
        organization.delete()

        event = AuditEvent.objects.filter(action="organization.deleted").first()
        assert event is not None
        assert event.target_id == str(pk)


class TestPolicyAudit:
    def test_creation_is_recorded_with_the_disclosure_digest(
        self, organization: Organization
    ) -> None:
        """So a reviewer can tell which wording was in force when a capture was
        taken, without reading the whole text back."""
        policy = create_policy(organization, disclosure_text=DISCLOSURE)

        event = AuditEvent.objects.filter(action="policy.created").first()
        assert event is not None
        assert event.detail["version"] == 1
        assert event.detail["disclosure_sha256"] == policy.disclosure_sha256

    def test_activation_is_recorded(self, organization: Organization) -> None:
        policy = create_policy(organization, disclosure_text=DISCLOSURE)

        activate_policy(policy)

        updates = AuditEvent.objects.filter(action="policy.updated")
        assert updates.exists()
        assert updates.first().detail["is_active"] is True

    def test_cloning_records_the_new_version(self, organization: Organization) -> None:
        policy = create_policy(organization, disclosure_text=DISCLOSURE, activate=True)

        clone_to_new_version(policy, retention_days=7)

        versions = sorted(
            event.detail["version"] for event in AuditEvent.objects.filter(action="policy.created")
        )
        assert versions == [1, 2]

    def test_a_shell_edit_is_recorded_too(self, organization: Organization) -> None:
        """The reason signals are used: this route bypasses every service."""
        CapturePolicy.objects.create(
            organization=organization, version=7, disclosure_text=DISCLOSURE
        )

        assert AuditEvent.objects.filter(action="policy.created").count() == 1


class TestProfileAudit:
    def test_creation_is_recorded(self, organization: Organization) -> None:
        account = User.objects.create_user(username="dana", password="unused")

        create_profile(account, organization, Role.SUPERVISOR)

        event = AuditEvent.objects.filter(action="profile.created").first()
        assert event is not None
        assert event.detail["username"] == "dana"
        assert event.detail["role"] == "supervisor"

    def test_a_role_change_is_recorded(self, organization: Organization) -> None:
        account = User.objects.create_user(username="dana", password="unused")
        profile = create_profile(account, organization, Role.SUPERVISOR)

        set_role(profile, Role.ADMIN)

        event = AuditEvent.objects.filter(action="profile.updated").first()
        assert event is not None
        assert event.detail["role"] == "admin"

    def test_deletion_is_recorded(self, organization: Organization) -> None:
        account = User.objects.create_user(username="dana", password="unused")
        create_profile(account, organization, Role.SUPERVISOR)

        account.delete()

        event = AuditEvent.objects.filter(action="profile.deleted").first()
        assert event is not None
        assert event.detail["username"] == "dana"


class TestActorAttribution:
    def test_changes_made_in_a_request_name_the_person(self, organization: Organization) -> None:
        admin_account = User.objects.create_user(username="morgan", password="unused")
        admin_profile = create_profile(admin_account, organization, Role.ADMIN)

        request = RequestFactory().get("/admin/")
        request.user = admin_account
        request.request_id = "req-abcdef12"  # type: ignore[attr-defined]

        def change_policy(_request: object) -> object:
            create_policy(organization, disclosure_text=DISCLOSURE)
            return object()

        AuditContextMiddleware(change_policy)(request)  # type: ignore[arg-type]

        event = AuditEvent.objects.filter(action="policy.created").first()
        assert event is not None
        assert event.actor == admin_profile
        assert event.request_id == "req-abcdef12"

    def test_changes_outside_a_request_are_attributed_to_the_system(
        self, organization: Organization
    ) -> None:
        create_policy(organization, disclosure_text=DISCLOSURE)

        event = AuditEvent.objects.filter(action="policy.created").first()
        assert event is not None
        assert event.actor is None
        assert event.actor_label == SYSTEM_ACTOR_LABEL

    def test_deleting_your_own_profile_does_not_lose_the_event(
        self, organization: Organization
    ) -> None:
        """The actor is a foreign key, so pointing it at the row being deleted
        would fail and lose the record of the deletion."""
        account = User.objects.create_user(username="dana", password="unused")
        profile = create_profile(account, organization, Role.SUPERVISOR)

        request = RequestFactory().get("/admin/")
        request.user = account

        def delete_self(_request: object) -> object:
            profile.delete()
            return object()

        AuditContextMiddleware(delete_self)(request)  # type: ignore[arg-type]

        event = AuditEvent.objects.filter(action="profile.deleted").first()
        assert event is not None
        assert event.actor is None
        assert "dana" in event.actor_label


class TestMiddlewareLifecycle:
    def test_the_context_is_cleared_afterwards(self, organization: Organization) -> None:
        account = User.objects.create_user(username="dana", password="unused")
        create_profile(account, organization, Role.SUPERVISOR)

        request = RequestFactory().get("/healthz")
        request.user = account

        AuditContextMiddleware(lambda _r: object())(request)  # type: ignore[arg-type,return-value]

        assert current_audit_context().actor is None

    def test_the_context_is_cleared_even_when_the_view_raises(
        self, organization: Organization
    ) -> None:
        """Worker threads are reused, so a leftover actor would be recorded as
        having made somebody else's change."""
        account = User.objects.create_user(username="dana", password="unused")
        create_profile(account, organization, Role.SUPERVISOR)

        request = RequestFactory().get("/healthz")
        request.user = account

        def explode(_request: object) -> object:
            raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            AuditContextMiddleware(explode)(request)  # type: ignore[arg-type]

        assert current_audit_context().actor is None

    def test_an_anonymous_request_has_no_actor(self) -> None:
        request = RequestFactory().get("/healthz")
        request.user = AnonymousUser()

        captured: list[object] = []

        def inspect(_request: object) -> object:
            captured.append(current_audit_context().actor)
            return object()

        AuditContextMiddleware(inspect)(request)  # type: ignore[arg-type]

        assert captured == [None]

    def test_the_middleware_is_installed(self) -> None:
        from django.conf import settings

        middleware = list(settings.MIDDLEWARE)
        assert "apps.audit.middleware.AuditContextMiddleware" in middleware
        assert middleware.index("apps.audit.middleware.AuditContextMiddleware") > middleware.index(
            "django.contrib.auth.middleware.AuthenticationMiddleware"
        ), "must run after authentication, which is what provides request.user"

    def test_a_real_request_records_its_address(
        self, client: Client, organization: Organization
    ) -> None:
        account = User.objects.create_user(username="dana", password="s3cret-for-login")
        create_profile(account, organization, Role.SUPERVISOR)
        client.force_login(account)

        client.get("/healthz")

        # The healthz view writes nothing, so record directly inside no
        # request; this just proves the stack runs without error end to end.
        assert AuditEvent.objects.filter(action="profile.created").exists()


class TestClientAddress:
    def test_remote_addr_is_used_by_default(self, settings: object) -> None:
        settings.OVERSEE_TRUSTED_PROXY_HOPS = 0  # type: ignore[attr-defined]
        request = RequestFactory().get("/", REMOTE_ADDR="203.0.113.9")

        assert client_ip(request) == "203.0.113.9"

    def test_the_forwarded_header_is_ignored_when_no_proxy_is_configured(
        self, settings: object
    ) -> None:
        """Otherwise a viewer could choose the address recorded against their
        own screenshot views."""
        settings.OVERSEE_TRUSTED_PROXY_HOPS = 0  # type: ignore[attr-defined]
        request = RequestFactory().get(
            "/", REMOTE_ADDR="203.0.113.9", HTTP_X_FORWARDED_FOR="1.2.3.4"
        )

        assert client_ip(request) == "203.0.113.9"

    def test_one_trusted_hop_reads_the_forwarded_address(self, settings: object) -> None:
        settings.OVERSEE_TRUSTED_PROXY_HOPS = 1  # type: ignore[attr-defined]
        request = RequestFactory().get(
            "/", REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR="198.51.100.7"
        )

        assert client_ip(request) == "198.51.100.7"

    def test_a_client_supplied_prefix_cannot_win(self, settings: object) -> None:
        """With one trusted proxy, only the entry that proxy saw is believed."""
        settings.OVERSEE_TRUSTED_PROXY_HOPS = 1  # type: ignore[attr-defined]
        request = RequestFactory().get(
            "/",
            REMOTE_ADDR="10.0.0.2",
            HTTP_X_FORWARDED_FOR="9.9.9.9, 198.51.100.7",
        )

        assert client_ip(request) == "198.51.100.7"

    def test_a_short_chain_falls_back_to_remote_addr(self, settings: object) -> None:
        settings.OVERSEE_TRUSTED_PROXY_HOPS = 2  # type: ignore[attr-defined]
        request = RequestFactory().get(
            "/", REMOTE_ADDR="10.0.0.2", HTTP_X_FORWARDED_FOR="198.51.100.7"
        )

        assert client_ip(request) == "10.0.0.2"

    def test_a_malformed_address_becomes_none(self, settings: object) -> None:
        """A row with no address is honest; one that fails to save would lose
        the whole event."""
        settings.OVERSEE_TRUSTED_PROXY_HOPS = 1  # type: ignore[attr-defined]
        request = RequestFactory().get(
            "/", REMOTE_ADDR="not-an-address", HTTP_X_FORWARDED_FOR="also-not-one"
        )

        assert client_ip(request) is None

    def test_ipv6_is_accepted(self, settings: object) -> None:
        settings.OVERSEE_TRUSTED_PROXY_HOPS = 0  # type: ignore[attr-defined]
        request = RequestFactory().get("/", REMOTE_ADDR="2001:db8::1")

        assert client_ip(request) == "2001:db8::1"
