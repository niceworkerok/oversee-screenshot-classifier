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

from datetime import timedelta
from typing import TYPE_CHECKING, Any, ClassVar

from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.audit.context import current_audit_context

if TYPE_CHECKING:
    from apps.accounts.models import UserProfile

SYSTEM_ACTOR_LABEL = "system"

# How much watching one live-frame row stands for. See record_live_view.
LIVE_VIEW_WINDOW = timedelta(minutes=1)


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


class AccessTarget(models.TextChoices):
    SCREENSHOT = "screenshot", "Retained screenshot"
    LIVE_FRAME = "live_frame", "Live preview frame"


class ImageVariant(models.TextChoices):
    """Which rendering of an image was served.

    Recorded because the sizes mean different things. A thumbnail is a glance
    while scrolling a day; opening the full image is a deliberate look at
    somebody's screen, and the two should be distinguishable when the log is
    read back.
    """

    THUMB = "thumb", "Thumbnail"
    PREVIEW = "preview", "Preview"
    FULL = "full", "Full resolution"
    LIVE = "live", "Live frame"


class AccessLogManager(models.Manager.from_queryset(AppendOnlyQuerySet)):  # type: ignore[misc]
    def record_view(
        self,
        *,
        variant: str,
        screenshot: Any = None,
        device: Any = None,
        captured_at: Any = None,
        actor: UserProfile | _FromRequestContext | None = FROM_REQUEST_CONTEXT,
    ) -> AccessLog:
        """Record that someone is about to be shown an image.

        Called before the bytes are sent, never after. A row written afterwards
        would be missing exactly when it matters most — a view that failed
        part-way through still showed something (specs/constitution.md P2).
        """
        context = current_audit_context()
        effective_actor = context.actor if isinstance(actor, _FromRequestContext) else actor

        if screenshot is not None:
            target_kind = AccessTarget.SCREENSHOT
            device = device or screenshot.device
            captured_at = captured_at or screenshot.captured_at
            screenshot_id = str(screenshot.pk)
        else:
            target_kind = AccessTarget.LIVE_FRAME
            screenshot_id = ""

        return self.create(
            actor=effective_actor,
            actor_label=describe_actor(effective_actor),
            device=device,
            device_label=str(getattr(device, "hostname", "") or ""),
            target_kind=target_kind,
            screenshot=screenshot,
            screenshot_id_text=screenshot_id,
            captured_at=captured_at,
            variant=variant,
            source_ip=context.source_ip,
            request_id=context.request_id,
        )

    def record_live_view(self, *, device: Any, captured_at: Any = None) -> AccessLog | None:
        """Record that somebody is watching this device's screen right now.

        The live wall is not a click, it is a stare: a tile refreshes every
        fifteen seconds for as long as the page is open, so logging each fetch
        would write a few thousand identical rows a day per machine and bury
        the deliberate views in F1 that the log exists to surface.

        So a row means "this person was watching this machine during this
        minute", and a minute of watching writes one. Nothing is lost by it:
        you cannot watch a minute without producing a row, and four rows
        reading 10:00:00, 10:00:15, 10:00:30 and 10:00:45 answer no question
        that one row reading 10:00:00 does not. The run of rows still shows how
        long somebody watched and when they stopped (specs/constitution.md P2).

        Returns the row, or None when this minute is already recorded.
        """
        context = current_audit_context()
        actor = context.actor

        already = self.filter(
            actor=actor,
            device=device,
            target_kind=AccessTarget.LIVE_FRAME,
            accessed_at__gte=timezone.now() - LIVE_VIEW_WINDOW,
        ).exists()
        if already:
            return None

        return self.record_view(
            variant=ImageVariant.LIVE,
            device=device,
            captured_at=captured_at,
            actor=actor,
        )

    def for_screenshot(self, screenshot_id: Any) -> models.QuerySet[AccessLog]:
        """Who has looked at one image.

        Matches on the stored text rather than the foreign key, so the answer
        survives the screenshot being deleted by retention.
        """
        return self.filter(screenshot_id_text=str(screenshot_id))

    def by_actor(self, actor: Any) -> models.QuerySet[AccessLog]:
        return self.filter(actor=actor)


class AccessLog(models.Model):
    """One occasion on which somebody was shown a picture of someone's screen.

    Separate from AuditEvent, which records changes. This records looking, it
    is far higher in volume, and it is read by different questions: "who viewed
    this capture" and "what did this supervisor look at last week".

    Deliberately outside retention. The screenshots expire after thirty days;
    the record of who looked at them does not, because the accountability
    outlives the thing it describes. Everything needed to read a row back is
    duplicated as text here, so a row still answers its question after the
    image, the device and the account have all been removed.
    """

    actor = models.ForeignKey(
        "accounts.UserProfile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="image_views",
    )
    actor_label = models.CharField(
        max_length=200,
        default=SYSTEM_ACTOR_LABEL,
        help_text="Who looked, as recorded at the time. Survives account deletion.",
    )

    device = models.ForeignKey(
        "devices.Device",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="image_views",
    )
    device_label = models.CharField(
        max_length=200,
        blank=True,
        help_text="Whose screen it was. Survives the device being removed.",
    )

    target_kind = models.CharField(max_length=20, choices=AccessTarget.choices)
    screenshot = models.ForeignKey(
        "captures.Screenshot",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="views",
    )
    screenshot_id_text = models.CharField(
        max_length=64,
        blank=True,
        help_text="The screenshot's identifier as text, so the row outlives the image.",
    )
    captured_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="The moment that was looked at, as distinct from when it was looked at.",
    )

    variant = models.CharField(max_length=20, choices=ImageVariant.choices)
    accessed_at = models.DateTimeField(default=timezone.now, editable=False, db_index=True)
    source_ip = models.GenericIPAddressField(null=True, blank=True)
    request_id = models.CharField(max_length=64, blank=True)

    objects: ClassVar[AccessLogManager] = AccessLogManager()

    class Meta:
        ordering: ClassVar[list[str]] = ["-accessed_at", "-id"]
        indexes: ClassVar[list] = [
            # "Who looked at this capture" — asked when a capture is disputed.
            models.Index(fields=["screenshot_id_text"], name="access_screenshot"),
            # "What did this person look at" — asked when a reviewer is.
            models.Index(fields=["actor", "-accessed_at"], name="access_actor_recent"),
            models.Index(fields=["device", "-accessed_at"], name="access_device_recent"),
        ]
        constraints: ClassVar[list] = [
            # A screenshot view that does not name its screenshot answers no
            # question at all.
            models.CheckConstraint(
                condition=~Q(target_kind=AccessTarget.SCREENSHOT) | ~Q(screenshot_id_text=""),
                name="screenshot_view_names_its_screenshot",
            ),
        ]

    def __str__(self) -> str:
        what = self.screenshot_id_text[:12] if self.screenshot_id_text else self.target_kind
        return f"{self.actor_label} viewed {what} ({self.variant})"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise AuditLogImmutableError(
                f"Access row {self.pk} cannot be modified. The log records what was looked at."
            )
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:  # noqa: ARG002
        raise AuditLogImmutableError(
            f"Access row {self.pk} cannot be deleted. The log records what was looked at."
        )
