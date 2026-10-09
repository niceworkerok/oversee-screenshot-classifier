"""Record configuration changes wherever they come from.

Signals are usually the wrong tool, because control flow hidden in a receiver
is hard to follow. Auditing is the exception that justifies them: the row has
to be written whether the change arrived through the admin site, the API, a
management command or a shell session. A service-layer call would be skipped by
whichever route someone used next, and the gap would be invisible
(specs/design.md §5.3).

What is NOT done here is the audit of screenshot access. That has to be written
before the bytes are served, not after the fact in a receiver, so it lives in
the view that serves them (specs/constitution.md P2).
"""

from __future__ import annotations

from typing import Any

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from apps.accounts.models import UserProfile
from apps.audit.context import current_audit_context
from apps.audit.models import AuditEvent, describe_actor
from apps.org.models import CapturePolicy, Organization


def _deletion_attribution(instance: UserProfile) -> dict[str, Any]:
    """Attribution overrides for someone deleting their own profile.

    The actor is a foreign key, so pointing it at the row being removed in this
    same transaction would fail and lose the event entirely. The key is
    dropped, but the name is kept: "somebody deleted this account" is not an
    audit trail.

    Returns nothing for the ordinary case, so the row is attributed normally.
    """
    actor = current_audit_context().actor
    if actor is not None and actor.pk == instance.pk:
        return {"actor": None, "actor_label": describe_actor(actor)}
    return {}


@receiver(post_save, sender=Organization, dispatch_uid="audit_organization_saved")
def organization_saved(
    sender: type[Organization],  # noqa: ARG001
    instance: Organization,
    created: bool,
    raw: bool = False,
    **kwargs: Any,  # noqa: ARG001
) -> None:
    if raw:
        return
    AuditEvent.objects.record(
        "organization.created" if created else "organization.updated",
        target=instance,
        detail={"slug": instance.slug, "name": instance.name},
    )


@receiver(post_delete, sender=Organization, dispatch_uid="audit_organization_deleted")
def organization_deleted(
    sender: type[Organization],  # noqa: ARG001
    instance: Organization,
    **kwargs: Any,  # noqa: ARG001
) -> None:
    AuditEvent.objects.record(
        "organization.deleted",
        target_type=Organization._meta.label,
        target_id=str(instance.pk),
        detail={"slug": instance.slug},
    )


@receiver(post_save, sender=CapturePolicy, dispatch_uid="audit_policy_saved")
def policy_saved(
    sender: type[CapturePolicy],  # noqa: ARG001
    instance: CapturePolicy,
    created: bool,
    raw: bool = False,
    **kwargs: Any,  # noqa: ARG001
) -> None:
    if raw:
        return
    AuditEvent.objects.record(
        "policy.created" if created else "policy.updated",
        target=instance,
        detail={
            "organization": instance.organization.slug,
            "version": instance.version,
            "is_active": instance.is_active,
            # Recorded so a reviewer can tell which wording was in force when a
            # capture was taken, without reading the whole text back.
            "disclosure_sha256": instance.disclosure_sha256,
        },
    )


@receiver(post_delete, sender=CapturePolicy, dispatch_uid="audit_policy_deleted")
def policy_deleted(
    sender: type[CapturePolicy],  # noqa: ARG001
    instance: CapturePolicy,
    **kwargs: Any,  # noqa: ARG001
) -> None:
    AuditEvent.objects.record(
        "policy.deleted",
        target_type=CapturePolicy._meta.label,
        target_id=str(instance.pk),
        detail={"version": instance.version},
    )


@receiver(post_save, sender=UserProfile, dispatch_uid="audit_profile_saved")
def profile_saved(
    sender: type[UserProfile],  # noqa: ARG001
    instance: UserProfile,
    created: bool,
    raw: bool = False,
    **kwargs: Any,  # noqa: ARG001
) -> None:
    if raw:
        return
    AuditEvent.objects.record(
        "profile.created" if created else "profile.updated",
        target=instance,
        detail={
            "username": str(instance.user),
            "organization": instance.organization.slug,
            "role": str(instance.role),
        },
    )


@receiver(post_delete, sender=UserProfile, dispatch_uid="audit_profile_deleted")
def profile_deleted(
    sender: type[UserProfile],  # noqa: ARG001
    instance: UserProfile,
    **kwargs: Any,  # noqa: ARG001
) -> None:
    AuditEvent.objects.record(
        "profile.deleted",
        target_type=UserProfile._meta.label,
        target_id=str(instance.pk),
        detail={"username": str(instance.user), "role": str(instance.role)},
        **_deletion_attribution(instance),
    )
