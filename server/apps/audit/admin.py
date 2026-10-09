"""Admin screens for the audit log.

Read-only, and that is the point. The log answers who changed the rules and who
looked at whose screen, and it is worth nothing if the people it describes can
edit it. The model refuses changes too; this closes the interface as well
(specs/constitution.md P2).
"""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.http import HttpRequest

from apps.audit.models import AuditEvent


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ("occurred_at", "action", "actor_label", "target_type", "target_id")
    list_filter = ("action",)
    search_fields = ("action", "actor_label", "target_id")
    date_hierarchy = "occurred_at"

    def has_add_permission(self, request: HttpRequest) -> bool:  # noqa: ARG002
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:  # noqa: ARG002
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:  # noqa: ARG002
        return False
