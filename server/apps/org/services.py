"""Operations on organizations and capture policies.

Views and admin actions call these rather than touching the models directly,
so the rules about versioning and activation live in one place
(specs/design.md §5.1).
"""

from __future__ import annotations

from typing import Any

import structlog
from django.db import transaction
from django.db.models import Max

from apps.org.models import CapturePolicy, Organization

logger = structlog.get_logger("oversee.org")


class NoActivePolicyError(Exception):
    """Raised when an organization has no active policy.

    Agents cannot be allowed a fallback of their own here. An agent that
    invented its own capture settings when the server had none would be
    monitoring on terms nobody approved, so this fails instead.
    """


def active_policy_for(organization: Organization) -> CapturePolicy:
    """The version agents should be running.

    Raises rather than returning None: every caller needs a policy, and a
    None that silently reaches an agent is the dangerous outcome.
    """
    policy = CapturePolicy.objects.filter(organization=organization, is_active=True).first()
    if policy is None:
        raise NoActivePolicyError(
            f"{organization} has no active capture policy. Create one and "
            "activate it before enrolling devices."
        )
    return policy


def next_version_for(organization: Organization) -> int:
    highest = CapturePolicy.objects.filter(organization=organization).aggregate(
        highest=Max("version")
    )["highest"]
    return (highest or 0) + 1


@transaction.atomic
def create_policy(
    organization: Organization,
    *,
    disclosure_text: str,
    created_by: Any | None = None,
    activate: bool = False,
    **overrides: Any,
) -> CapturePolicy:
    """Create the next policy version for an organization."""
    policy = CapturePolicy(
        organization=organization,
        version=next_version_for(organization),
        disclosure_text=disclosure_text,
        created_by=created_by,
        is_active=False,
        **overrides,
    )
    policy.full_clean(exclude=["version"])
    policy.save()

    if activate:
        activate_policy(policy)

    logger.info(
        "policy_created",
        organization=organization.slug,
        version=policy.version,
        activated=activate,
    )
    return policy


@transaction.atomic
def clone_to_new_version(
    policy: CapturePolicy,
    *,
    created_by: Any | None = None,
    activate: bool = False,
    **overrides: Any,
) -> CapturePolicy:
    """Copy a policy into a new, editable version.

    This is how a policy is "edited" once agents are using it. The original is
    left exactly as it was, so a screenshot taken under it can still be
    explained by the rules that actually applied at the time.
    """
    clone = CapturePolicy(
        organization=policy.organization,
        version=next_version_for(policy.organization),
        created_by=created_by,
        is_active=False,
    )
    for field in CapturePolicy.BEHAVIOURAL_FIELDS:
        setattr(clone, field, getattr(policy, field))
    for field, value in overrides.items():
        setattr(clone, field, value)

    clone.full_clean(exclude=["version"])
    clone.save()

    if activate:
        activate_policy(clone)

    logger.info(
        "policy_cloned",
        organization=policy.organization.slug,
        source_version=policy.version,
        new_version=clone.version,
        overrides=sorted(overrides),
        activated=activate,
    )
    return clone


@transaction.atomic
def activate_policy(policy: CapturePolicy) -> CapturePolicy:
    """Make this the version served to agents, deactivating any other.

    Deactivating first matters: the unique constraint allows only one active
    policy per organization, so doing it the other way round would fail.
    """
    CapturePolicy.objects.filter(organization=policy.organization, is_active=True).exclude(
        pk=policy.pk
    ).update(is_active=False)

    if not policy.is_active:
        policy.is_active = True
        # is_active is not a behavioural field, so this is allowed even on a
        # version agents already use.
        policy.save(update_fields=["is_active"])

    logger.info(
        "policy_activated",
        organization=policy.organization.slug,
        version=policy.version,
    )
    return policy
