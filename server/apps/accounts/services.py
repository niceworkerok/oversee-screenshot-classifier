"""Creating accounts and asking what someone is allowed to do.

Every permission question goes through here rather than reading `user.role`
at the call site, because a user with no Oversee profile must answer "no" to
all of them rather than raising an AttributeError that some caller catches and
turns into an accident.
"""

from __future__ import annotations

from typing import Any

import structlog
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.db import transaction

from apps.accounts.models import ADMIN_SITE_ROLES, Role, UserProfile
from apps.org.models import Organization

logger = structlog.get_logger("oversee.accounts")

UserLike = AbstractBaseUser | AnonymousUser | None


def profile_of(user: UserLike) -> UserProfile | None:
    """The user's Oversee profile, or None if they have none.

    Returns None rather than raising. A Django superuser created by
    `createsuperuser` has no profile, and neither does an anonymous visitor;
    both are ordinary situations that the permission checks below have to
    answer, not exceptions.
    """
    if user is None or not user.is_authenticated:
        return None
    return UserProfile.objects.filter(user_id=user.pk).select_related("organization").first()


def _has_role(user: UserLike, role: Role) -> bool:
    profile = profile_of(user)
    if profile is None or not profile.is_enabled:
        return False
    return profile.role == role


def is_admin(user: UserLike) -> bool:
    """True only for an Oversee administrator.

    A Django superuser is deliberately not treated as an Oversee admin. The
    superuser flag is a break-glass account for the person running the server;
    it should not silently confer a product role, because then revoking the
    role would not revoke the access.
    """
    return _has_role(user, Role.ADMIN)


def is_supervisor(user: UserLike) -> bool:
    return _has_role(user, Role.SUPERVISOR)


def is_auditor(user: UserLike) -> bool:
    return _has_role(user, Role.AUDITOR)


def may_open_admin_site(user: UserLike) -> bool:
    profile = profile_of(user)
    if profile is None or not profile.is_enabled:
        return False
    return profile.role in ADMIN_SITE_ROLES


@transaction.atomic
def create_profile(
    user: Any,
    organization: Organization,
    role: Role | str,
    *,
    display_timezone: str = "UTC",
) -> UserProfile:
    """Give a Django user an Oversee role."""
    profile = UserProfile(
        user=user,
        organization=organization,
        role=role,
        display_timezone=display_timezone,
    )
    profile.full_clean()
    profile.save()
    _sync_admin_site_access(profile)

    logger.info(
        "profile_created",
        user_id=user.pk,
        organization=organization.slug,
        role=str(profile.role),
    )
    return profile


@transaction.atomic
def set_role(profile: UserProfile, role: Role | str) -> UserProfile:
    """Change someone's role, keeping admin-site access in step.

    Doing both together is the point. If the role changed without the Django
    flag following, a demoted administrator would keep the admin site open.
    """
    previous = str(profile.role)
    profile.role = role
    profile.full_clean()
    profile.save(update_fields=["role"])
    _sync_admin_site_access(profile)

    logger.info(
        "profile_role_changed",
        user_id=profile.user_id,
        previous_role=previous,
        new_role=str(profile.role),
    )
    return profile


def _sync_admin_site_access(profile: UserProfile) -> None:
    """Point Django's is_staff at the Oversee role.

    is_superuser is never touched. That flag bypasses permission checks
    entirely, so granting it has to stay a deliberate act by whoever runs the
    server, not a side effect of assigning a role.
    """
    user = profile.user
    should_have_access = profile.may_open_admin_site
    if user.is_staff != should_have_access:
        user.is_staff = should_have_access
        user.save(update_fields=["is_staff"])
