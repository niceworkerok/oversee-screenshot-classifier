"""Admin screen for activity intervals.

Read-only. These rows are what a device observed, and an administrator editing
them would be editing the record of somebody's day into something it was not.
Corrections belong in the categorisation rules, which are the only part of the
answer a person is meant to change (specs/spec.md FR-T2).
"""

from __future__ import annotations

from typing import Any, ClassVar

from django.contrib import admin
from django.http import HttpRequest

from apps.activity.models import ActivityInterval


@admin.register(ActivityInterval)
class ActivityIntervalAdmin(admin.ModelAdmin):
    list_display = (
        "device",
        "kind",
        "foreground_process",
        "started_at",
        "minutes",
        "received_at",
    )
    list_filter: ClassVar[tuple[str, ...]] = ("kind", "device", "foreground_process")
    search_fields: ClassVar[tuple[str, ...]] = ("foreground_process", "foreground_title")
    date_hierarchy = "started_at"
    ordering: ClassVar[tuple[str, ...]] = ("-started_at",)

    @admin.display(description="Minutes", ordering="started_at")
    def minutes(self, obj: ActivityInterval) -> str:
        return f"{obj.duration_seconds / 60:.1f}"

    def get_queryset(self, request: HttpRequest) -> Any:
        return super().get_queryset(request).select_related("device")

    def has_add_permission(self, request: HttpRequest) -> bool:  # noqa: ARG002
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:  # noqa: ARG002
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:  # noqa: ARG002
        """Deletion belongs to retention, which removes a whole expired day at
        once rather than a row somebody disliked."""
        return False
