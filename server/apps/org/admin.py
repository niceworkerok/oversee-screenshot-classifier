"""Admin screens for organizations and capture policies."""

from __future__ import annotations

from typing import Any, ClassVar

from django.contrib import admin, messages
from django.http import HttpRequest

from apps.accounts.services import profile_of
from apps.org.models import CapturePolicy, Organization
from apps.org.services import activate_policy, clone_to_new_version


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "created_at")
    search_fields = ("name", "slug")
    prepopulated_fields: ClassVar[dict] = {"slug": ("name",)}


@admin.register(CapturePolicy)
class CapturePolicyAdmin(admin.ModelAdmin):
    """Create, clone and activate policy versions.

    A version an agent is already using cannot have its rules edited — the
    model refuses it — so this screen presents those fields as read-only and
    offers cloning instead. Showing an editable field that will raise on save
    would be a worse experience than showing the truth.
    """

    list_display = (
        "organization",
        "version",
        "is_active",
        "capture_interval_seconds",
        "retention_days",
        "in_use",
        "created_at",
    )
    list_filter = ("organization", "is_active")
    ordering = ("organization", "-version")
    readonly_fields = ("version", "created_at", "created_by", "disclosure_sha256")
    actions = ("clone_selected", "activate_selected")

    @admin.display(boolean=True, description="In use")
    def in_use(self, obj: CapturePolicy) -> bool:
        return obj.is_referenced

    def get_readonly_fields(
        self, request: HttpRequest, obj: CapturePolicy | None = None
    ) -> tuple[str, ...]:
        readonly = tuple(super().get_readonly_fields(request, obj))
        if obj is not None and obj.is_referenced:
            return readonly + CapturePolicy.BEHAVIOURAL_FIELDS
        return readonly

    def save_model(self, request: HttpRequest, obj: CapturePolicy, form: Any, change: bool) -> None:
        if not change and not obj.version:
            from apps.org.services import next_version_for

            obj.version = next_version_for(obj.organization)
        if not change:
            obj.created_by = profile_of(request.user)
        super().save_model(request, obj, form, change)

    @admin.action(description="Clone to a new editable version")
    def clone_selected(self, request: HttpRequest, queryset: Any) -> None:
        for policy in queryset:
            clone = clone_to_new_version(policy, created_by=profile_of(request.user))
            self.message_user(
                request,
                f"Cloned {policy.organization} v{policy.version} to v{clone.version}. "
                "Edit the new version, then activate it.",
                messages.SUCCESS,
            )

    @admin.action(description="Activate (agents will fetch this version)")
    def activate_selected(self, request: HttpRequest, queryset: Any) -> None:
        if queryset.count() != 1:
            self.message_user(
                request,
                "Select exactly one version: an organization can only have one active policy.",
                messages.ERROR,
            )
            return
        policy = queryset.first()
        activate_policy(policy)
        self.message_user(
            request,
            f"{policy.organization} is now on policy v{policy.version}. "
            "Agents apply it at their next poll.",
            messages.SUCCESS,
        )
