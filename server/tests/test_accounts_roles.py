"""Roles, and the permission questions asked of them.

The cases that matter most are the ones with no profile at all. A Django
superuser made by `createsuperuser` has no Oversee role, and neither does an
anonymous visitor. Both must answer "no" to every permission question rather
than raising, because an exception somewhere in a permission check is how
access gets granted by accident.
"""

from __future__ import annotations

import pytest
from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import ValidationError

from apps.accounts.models import ADMIN_SITE_ROLES, Role, UserProfile, validate_timezone
from apps.accounts.services import (
    create_profile,
    is_admin,
    is_auditor,
    is_supervisor,
    may_open_admin_site,
    profile_of,
    set_role,
)
from apps.org.models import Organization

pytestmark = pytest.mark.django_db

ALL_PREDICATES = (is_admin, is_supervisor, is_auditor, may_open_admin_site)


@pytest.fixture
def organization() -> Organization:
    return Organization.objects.create(name="Acme Logistics", slug="acme")


@pytest.fixture
def user() -> User:
    return User.objects.create_user(username="dana", password="not-used-here")


def profile_with(organization: Organization, role: Role, username: str = "person") -> UserProfile:
    account = User.objects.create_user(username=username, password="not-used-here")
    return create_profile(account, organization, role)


class TestRolePredicates:
    @pytest.mark.parametrize(
        ("role", "expected"),
        [
            (Role.ADMIN, is_admin),
            (Role.SUPERVISOR, is_supervisor),
            (Role.AUDITOR, is_auditor),
        ],
    )
    def test_each_role_matches_only_its_own_predicate(
        self, organization: Organization, role: Role, expected: object
    ) -> None:
        profile = profile_with(organization, role)

        matching = [
            predicate
            for predicate in (is_admin, is_supervisor, is_auditor)
            if predicate(profile.user)
        ]

        assert matching == [expected]

    def test_a_supervisor_is_not_an_admin(self, organization: Organization) -> None:
        """The separation is the point: reading screenshots and setting the
        rules are different jobs."""
        profile = profile_with(organization, Role.SUPERVISOR)

        assert not is_admin(profile.user)


class TestNoProfileMeansNoPermission:
    @pytest.mark.parametrize("predicate", ALL_PREDICATES)
    def test_a_user_without_a_profile_is_refused(self, user: User, predicate: object) -> None:
        assert predicate(user) is False  # type: ignore[operator]

    @pytest.mark.parametrize("predicate", ALL_PREDICATES)
    def test_an_anonymous_visitor_is_refused(self, predicate: object) -> None:
        assert predicate(AnonymousUser()) is False  # type: ignore[operator]

    @pytest.mark.parametrize("predicate", ALL_PREDICATES)
    def test_none_is_refused(self, predicate: object) -> None:
        assert predicate(None) is False  # type: ignore[operator]

    @pytest.mark.parametrize("predicate", ALL_PREDICATES)
    def test_a_django_superuser_gets_no_oversee_role(self, predicate: object) -> None:
        """The superuser flag is a break-glass account for whoever runs the
        server. If it granted a product role, revoking the role would not
        revoke the access."""
        root = User.objects.create_superuser(
            username="root",
            email="root@example.test",
            password="not-used-here",
        )

        assert predicate(root) is False  # type: ignore[operator]

    def test_profile_lookup_returns_none_rather_than_raising(self, user: User) -> None:
        assert profile_of(user) is None


class TestDisabledAccounts:
    @pytest.mark.parametrize("predicate", ALL_PREDICATES)
    def test_a_disabled_user_loses_every_permission(
        self, organization: Organization, predicate: object
    ) -> None:
        profile = profile_with(organization, Role.ADMIN)
        profile.user.is_active = False
        profile.user.save(update_fields=["is_active"])

        assert predicate(profile.user) is False  # type: ignore[operator]

    def test_enabled_state_is_read_from_the_django_user(self, organization: Organization) -> None:
        """One switch, not two. A second enable flag here would eventually
        disagree with Django's, and the permissive answer might win."""
        profile = profile_with(organization, Role.SUPERVISOR)
        assert profile.is_enabled

        profile.user.is_active = False
        assert not profile.is_enabled

    def test_there_is_no_second_active_flag_on_the_profile(self) -> None:
        assert "is_active" not in {field.name for field in UserProfile._meta.fields}


class TestAdminSiteAccess:
    @pytest.mark.parametrize("role", [Role.ADMIN, Role.AUDITOR])
    def test_admins_and_auditors_may_open_the_admin_site(
        self, organization: Organization, role: Role
    ) -> None:
        profile = profile_with(organization, role)

        assert may_open_admin_site(profile.user)
        profile.user.refresh_from_db()
        assert profile.user.is_staff

    def test_a_supervisor_may_not(self, organization: Organization) -> None:
        """Supervisors work in the review application, where every screenshot
        they open is logged. The admin site would route around that
        (specs/constitution.md P2)."""
        profile = profile_with(organization, Role.SUPERVISOR)

        assert not may_open_admin_site(profile.user)
        profile.user.refresh_from_db()
        assert not profile.user.is_staff

    def test_role_set_matches_the_models_declaration(self) -> None:
        assert set(ADMIN_SITE_ROLES) == {Role.ADMIN, Role.AUDITOR}

    def test_creating_a_profile_never_grants_superuser(self, organization: Organization) -> None:
        profile = profile_with(organization, Role.ADMIN)

        profile.user.refresh_from_db()
        assert not profile.user.is_superuser


class TestRoleChanges:
    def test_promoting_opens_the_admin_site(self, organization: Organization) -> None:
        profile = profile_with(organization, Role.SUPERVISOR)

        set_role(profile, Role.ADMIN)

        # Read the row back fresh rather than refreshing the object set_role
        # already touched, so this asserts what was actually stored.
        reloaded = User.objects.get(pk=profile.user_id)
        assert reloaded.is_staff
        assert is_admin(reloaded)

    def test_demoting_closes_the_admin_site(self, organization: Organization) -> None:
        """Without this, a demoted administrator keeps the admin site open."""
        profile = profile_with(organization, Role.ADMIN)
        assert profile.user.is_staff

        set_role(profile, Role.SUPERVISOR)

        reloaded = User.objects.get(pk=profile.user_id)
        assert not reloaded.is_staff
        assert not is_admin(reloaded)

    def test_an_unknown_role_is_refused(self, organization: Organization) -> None:
        profile = profile_with(organization, Role.SUPERVISOR)

        with pytest.raises(ValidationError) as exc:
            set_role(profile, "superadmin")

        assert "role" in exc.value.message_dict


class TestProfileConstraints:
    def test_a_user_may_have_only_one_profile(self, organization: Organization, user: User) -> None:
        create_profile(user, organization, Role.SUPERVISOR)

        with pytest.raises(ValidationError):
            create_profile(user, organization, Role.ADMIN)

    def test_deleting_an_organization_with_members_is_refused(
        self, organization: Organization
    ) -> None:
        """Otherwise removing an organization would quietly erase the accounts
        of the people who worked there, and the record of what they viewed."""
        from django.db.models import ProtectedError

        profile_with(organization, Role.SUPERVISOR)

        with pytest.raises(ProtectedError):
            organization.delete()

    def test_deleting_a_user_removes_their_profile(
        self, organization: Organization, user: User
    ) -> None:
        create_profile(user, organization, Role.SUPERVISOR)

        user.delete()

        assert UserProfile.objects.count() == 0

    def test_str_names_the_person_and_the_role(self, organization: Organization) -> None:
        profile = profile_with(organization, Role.AUDITOR, username="ada")

        assert str(profile) == "ada (Auditor)"


class TestDisplayTimezone:
    def test_defaults_to_utc(self, organization: Organization) -> None:
        assert profile_with(organization, Role.SUPERVISOR).display_timezone == "UTC"

    @pytest.mark.parametrize("zone", ["Europe/London", "America/New_York", "Asia/Seoul"])
    def test_real_zones_are_accepted(self, zone: str) -> None:
        validate_timezone(zone)

    @pytest.mark.parametrize("zone", ["Mars/Olympus", "GMT+9", "", "europe/london"])
    def test_invented_zones_are_refused(self, zone: str) -> None:
        """A typo does not corrupt stored data, since storage is UTC, but it
        does mean a reviewer reads a capture against the wrong wall clock."""
        with pytest.raises(ValidationError):
            validate_timezone(zone)

    def test_a_bad_zone_is_caught_when_creating_a_profile(
        self, organization: Organization, user: User
    ) -> None:
        with pytest.raises(ValidationError) as exc:
            create_profile(user, organization, Role.SUPERVISOR, display_timezone="Mars/Olympus")

        assert "display_timezone" in exc.value.message_dict
