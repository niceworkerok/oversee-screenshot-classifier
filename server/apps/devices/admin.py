"""Admin screens for devices, enrolment tokens and credentials.

Screenshots are deliberately absent from the admin site, and will stay absent.
Every look at an image has to go through the dashboard view that records it
first, and a model registered here would be a second, unaudited way to see one
(specs/constitution.md P2).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, ClassVar

from django import forms
from django.contrib import admin, messages
from django.http import HttpRequest

from apps.accounts.services import profile_of
from apps.devices.models import Device, DeviceCredential, EnrollmentToken, Heartbeat
from apps.devices.services import (
    decommission_device,
    issue_enrollment_token,
    revoke_device,
)

# Where the one-time plaintext is parked between save and response, so it can
# be shown once. On the request, never on the admin instance: ModelAdmin is a
# singleton shared by every request, and stashing it there would hand one
# administrator's token to whoever asked next.
ISSUED_TOKEN_ATTR = "_oversee_issued_token"  # noqa: S105 - a request attribute name


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = (
        "hostname",
        "organization",
        "status",
        "online",
        "last_capture_at",
        "spool_depth",
        "policy_version_applied",
        "stale_policy",
    )
    list_filter = ("organization", "status")
    search_fields = ("hostname", "machine_fingerprint", "os_username")
    readonly_fields = (
        "id",
        "machine_fingerprint",
        "enrolled_at",
        "revoked_at",
        "revoked_by",
        "decommissioned_at",
        "last_heartbeat_at",
        "last_capture_at",
        "spool_depth",
        "clock_offset_ms",
        "policy_version_applied",
        "display_topology",
    )
    actions = ("revoke_selected", "decommission_selected")

    @admin.display(boolean=True, description="Online")
    def online(self, obj: Device) -> bool:
        return obj.is_online

    @admin.display(boolean=True, description="Stale policy")
    def stale_policy(self, obj: Device) -> bool:
        return obj.is_policy_stale

    @admin.action(description="Revoke (agent stops capturing and purges its spool)")
    def revoke_selected(self, request: HttpRequest, queryset: Any) -> None:
        actor = profile_of(request.user)
        for device in queryset:
            revoke_device(device, revoked_by=actor, reason="Revoked from admin site")
        self.message_user(
            request,
            f"Revoked {queryset.count()} device(s). Each agent stops at its next policy "
            "poll, so allow a few minutes. Existing captures are kept until retention "
            "expires them.",
            messages.WARNING,
        )

    @admin.action(description="Mark decommissioned (agent has been removed)")
    def decommission_selected(self, request: HttpRequest, queryset: Any) -> None:
        for device in queryset:
            decommission_device(device, reason="Decommissioned from admin site")
        self.message_user(
            request, f"Marked {queryset.count()} device(s) decommissioned.", messages.SUCCESS
        )


class EnrollmentTokenForm(forms.ModelForm):
    """Create a token by choosing who it is for and how long it lasts.

    The code itself is not a field: it is generated on save and shown once.
    """

    lifetime_hours = forms.IntegerField(
        min_value=1,
        max_value=720,
        initial=48,
        help_text="How long the code stays usable. Shorter is safer.",
    )

    class Meta:
        model = EnrollmentToken
        fields: ClassVar[tuple[str, ...]] = ("organization", "policy", "note")


@admin.register(EnrollmentToken)
class EnrollmentTokenAdmin(admin.ModelAdmin):
    list_display = ("organization", "policy", "state", "note", "created_at", "expires_at")
    list_filter = ("organization",)
    readonly_fields = (
        "token_hash",
        "created_at",
        "created_by",
        "expires_at",
        "consumed_at",
        "consumed_by_device",
    )

    def get_form(
        self, request: HttpRequest, obj: Any = None, change: bool = False, **kwargs: Any
    ) -> Any:
        if obj is None:
            kwargs["form"] = EnrollmentTokenForm
        return super().get_form(request, obj, change=change, **kwargs)

    def save_model(
        self, request: HttpRequest, obj: EnrollmentToken, form: Any, change: bool
    ) -> None:
        if change:
            super().save_model(request, obj, form, change)
            return

        # Created through the service so the code is generated, hashed and
        # audited in one place rather than duplicated here.
        issued = issue_enrollment_token(
            obj.organization,
            obj.policy,
            created_by=profile_of(request.user),
            note=obj.note,
            lifetime=timedelta(hours=form.cleaned_data["lifetime_hours"]),
        )
        # Point the admin's redirect and change-log entry at the row the
        # service created.
        obj.pk = issued.token.pk
        obj.token_hash = issued.token.token_hash
        obj.expires_at = issued.token.expires_at
        setattr(request, ISSUED_TOKEN_ATTR, issued.plaintext)

    def response_add(self, request: HttpRequest, obj: Any, post_url_continue: Any = None) -> Any:
        plaintext = getattr(request, ISSUED_TOKEN_ATTR, None)
        if plaintext:
            self.message_user(
                request,
                f"Enrolment code: {plaintext} — copy it now. "
                "Only a digest is stored, so this cannot be shown again.",
                messages.WARNING,
            )
        return super().response_add(request, obj, post_url_continue)


@admin.register(DeviceCredential)
class DeviceCredentialAdmin(admin.ModelAdmin):
    """Read-only. Credentials are issued and rotated by the agent protocol.

    Visible so an administrator can see that a revoked device's credentials
    really were withdrawn, and spot a device holding an unexpected number of
    them.
    """

    list_display = ("device", "state", "issued_at", "expires_at", "used_at", "revoked_at")
    list_filter = ("device__organization",)

    def has_add_permission(self, request: HttpRequest) -> bool:  # noqa: ARG002
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:  # noqa: ARG002
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:  # noqa: ARG002
        return False


@admin.register(Heartbeat)
class HeartbeatAdmin(admin.ModelAdmin):
    """Read-only. Telemetry a person edited would answer the question "why did
    this device go quiet" with whatever they preferred."""

    list_display = (
        "device",
        "received_at",
        "agent_version",
        "spool_depth",
        "clock_offset_ms",
        "policy_version_applied",
    )
    list_filter: ClassVar[tuple[str, ...]] = ("device", "agent_version")
    date_hierarchy = "received_at"
    ordering: ClassVar[tuple[str, ...]] = ("-received_at",)

    def get_queryset(self, request: HttpRequest) -> Any:
        return super().get_queryset(request).select_related("device")

    def has_add_permission(self, request: HttpRequest) -> bool:  # noqa: ARG002
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:  # noqa: ARG002
        return False
