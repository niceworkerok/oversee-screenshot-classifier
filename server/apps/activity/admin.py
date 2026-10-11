"""Admin screen for activity intervals.

Read-only. These rows are what a device observed, and an administrator editing
them would be editing the record of somebody's day into something it was not.
Corrections belong in the categorisation rules, which are the only part of the
answer a person is meant to change (specs/spec.md FR-T2) — and which are
edited further down this file.
"""

from __future__ import annotations

from typing import Any, ClassVar

from django.contrib import admin
from django.http import HttpRequest
from django.utils.html import format_html

from apps.activity.models import ActivityInterval, Category, CategoryRule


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


class CategoryRuleInline(admin.TabularInline):
    """The rules sit inside their category, because a category with no rules
    claims nothing and the two are never usefully edited apart."""

    model = CategoryRule
    extra = 1
    fields = ("position", "field", "pattern")


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    """The only part of the answer an administrator is meant to change.

    Editing an interval would be editing the record of somebody's day into
    something it was not. Editing a rule re-describes the same day, which is
    the point: the observations stay, and what we say about them is arguable
    and visible.
    """

    list_display = ("name", "organization", "position", "colour_swatch", "rule_count")
    list_filter: ClassVar[tuple[str, ...]] = ("organization",)
    search_fields: ClassVar[tuple[str, ...]] = ("name", "rules__pattern")
    ordering: ClassVar[tuple[str, ...]] = ("position", "name")
    inlines: ClassVar[list[Any]] = [CategoryRuleInline]

    @admin.display(description="Colour")
    def colour_swatch(self, obj: Category) -> str:
        return format_html(
            '<span style="display:inline-block;width:14px;height:14px;'
            'border:1px solid #ccc;background:{}"></span> {}',
            obj.colour,
            obj.colour,
        )

    @admin.display(description="Rules")
    def rule_count(self, obj: Category) -> int:
        return obj.rules.count()

    def get_queryset(self, request: HttpRequest) -> Any:
        return super().get_queryset(request).select_related("organization")
