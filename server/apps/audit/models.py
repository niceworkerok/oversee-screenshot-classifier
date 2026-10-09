"""The accountability record.

This product watches people, so it has to be possible to answer who changed
the rules, who was given access, and later, who looked at whose screen. That
answer is worth nothing if the record can be edited by the people it describes
(specs/constitution.md P2).

So the log is append-only, and that is enforced here rather than only in the
admin site. A row cannot be updated or deleted through the ORM, a queryset, a
shell session or a data migration. The admin configuration later adds the same
restriction at the interface level, but this is the layer that makes it true.

Audit rows are also deliberately exempt from the capture retention job. The
screenshots expire; the record of who looked at them does not.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from django.db import models
from django.utils import timezone

from apps.audit.context import current_audit_context

if TYPE_CHECKING:
    from apps.accounts.models import UserProfile

SYSTEM_ACTOR_LABEL = "system"


class _FromRequestContext:
    """Sentinel distinguishing "no actor given" from "deliberately no actor".

    Without it, a caller that must record a system action — because naming the
    real actor would break a foreign key, say — cannot express that, since
    passing None would silently fall back to whoever the request bound.
    """


FROM_REQUEST_CONTEXT = _FromRequestContext()


class AuditLogImmutableError(Exception):
    """Raised on any attempt to change or remove an audit row.

    Not a ValidationError. This is not bad input to show beside a form field;
    it is an attempt to edit the record of what happened, and it must fail
    wherever it comes from.
    """


class AppendOnlyQuerySet(models.QuerySet):
    """A queryset that refuses bulk rewrites."""

    # The arguments are ignored but must match Django's signatures, so a
    # caller reaches this refusal rather than a TypeError.
    def update(self, **kwargs: Any) -> int:  # noqa: ARG002
        raise AuditLogImmutableError("Audit rows cannot be updated. The log records what happened.")

    def delete(self) -> tuple[int, dict[str, int]]:
        raise AuditLogImmutableError("Audit rows cannot be deleted. The log records what happened.")


class AuditEventManager(models.Manager.from_queryset(AppendOnlyQuerySet)):  # type: ignore[misc]
    def record(
        self,
        action: str,
        *,
        target: models.Model | None = None,
        target_type: str = "",
        target_id: str = "",
        detail: dict[str, Any] | None = None,
        actor: UserProfile | _FromRequestContext | None = FROM_REQUEST_CONTEXT,
        actor_label: str | None = None,
    ) -> AuditEvent:
        """Write one audit row, filling in the actor from the request context.

        An explicit actor wins, so a management command can name who it is
        acting for, and an explicit None forces a system attribution. Left
        unset, the actor bound by the request middleware is used, and if there
        is none the row is attributed to the system.

        actor_label can be set independently of the foreign key, for the case
        where the actor is being deleted in this same transaction: the key has
        to be dropped, but the name must survive.
        """
        context = current_audit_context()
        effective_actor = context.actor if isinstance(actor, _FromRequestContext) else actor

        if target is not None:
            target_type = target_type or target._meta.label
            target_id = target_id or str(target.pk)

        return self.create(
            actor=effective_actor,
            actor_label=actor_label or describe_actor(effective_actor),
            action=action,
            target_type=target_type,
            target_id=target_id,
            source_ip=context.source_ip,
            request_id=context.request_id,
            detail=detail or {},
        )


def describe_actor(actor: UserProfile | None) -> str:
    """A human-readable actor name, frozen at the time of the event.

    Stored alongside the foreign key because the key can become null: an
    account gets deleted, and an audit row saying "someone, we no longer know
    who, viewed this screenshot" is not an audit trail.
    """
    if actor is None:
        return SYSTEM_ACTOR_LABEL
    return f"{actor.user} ({actor.role})"


class AuditEvent(models.Model):
    """One thing that happened, and who caused it."""

    # Dotted names, e.g. policy.activated, profile.role_changed, device.revoked.
    # A flat string rather than choices on purpose: every app adds its own
    # actions, and a central enum would make audit a dependency of everything.
    action = models.CharField(max_length=100, db_index=True)

    actor = models.ForeignKey(
        "accounts.UserProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="audit_events",
    )
    actor_label = models.CharField(
        max_length=200,
        default=SYSTEM_ACTOR_LABEL,
        help_text="Who acted, as recorded at the time. Survives account deletion.",
    )

    target_type = models.CharField(max_length=100, blank=True)
    target_id = models.CharField(max_length=100, blank=True)

    occurred_at = models.DateTimeField(default=timezone.now, editable=False, db_index=True)
    source_ip = models.GenericIPAddressField(null=True, blank=True)
    request_id = models.CharField(max_length=64, blank=True)
    detail = models.JSONField(default=dict, blank=True)

    objects: ClassVar[AuditEventManager] = AuditEventManager()

    class Meta:
        ordering: ClassVar[list[str]] = ["-occurred_at", "-id"]
        indexes: ClassVar[list] = [
            models.Index(fields=["actor", "-occurred_at"], name="audit_actor_recent"),
            models.Index(fields=["target_type", "target_id"], name="audit_target"),
        ]

    def __str__(self) -> str:
        where = f" on {self.target_type}:{self.target_id}" if self.target_type else ""
        return f"{self.action} by {self.actor_label}{where}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise AuditLogImmutableError(
                f"Audit row {self.pk} cannot be modified. The log records what happened."
            )
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:  # noqa: ARG002
        raise AuditLogImmutableError(
            f"Audit row {self.pk} cannot be deleted. The log records what happened."
        )
