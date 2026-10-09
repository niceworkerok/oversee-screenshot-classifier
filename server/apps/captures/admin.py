"""Admin screens for the captures app.

Only `CaptureGap` is registered, and that is a deliberate boundary rather than
an accident of what has been built so far.

`Screenshot`, `ImageAsset` and `LiveFrame` must never appear here. Every look at
an image has to pass through the dashboard view that records the access first,
and a model registered on the admin site would be a second, unaudited way to
see one (specs/constitution.md P2). `CaptureGap` is safe because it is a record
of images that no longer exist.
"""

from __future__ import annotations

from typing import Any, ClassVar

from django.contrib import admin
from django.http import HttpRequest

from apps.captures.models import CaptureGap


@admin.register(CaptureGap)
class CaptureGapAdmin(admin.ModelAdmin):
    """Read-only.

    This is the explanation for a hole in somebody's timeline. An administrator
    able to edit it could edit the explanation away, which would leave the hole
    looking like a person who did no work.
    """

    list_display = (
        "device",
        "reason",
        "earliest_captured_at",
        "minutes",
        "capture_count",
        "megabytes",
        "reported_at",
    )
    list_filter: ClassVar[tuple[str, ...]] = ("reason", "device")
    date_hierarchy = "earliest_captured_at"
    ordering: ClassVar[tuple[str, ...]] = ("-earliest_captured_at",)

    @admin.display(description="Minutes lost")
    def minutes(self, obj: CaptureGap) -> str:
        return f"{obj.window.total_seconds() / 60:.0f}"

    @admin.display(description="MB freed")
    def megabytes(self, obj: CaptureGap) -> str:
        return f"{obj.bytes_freed / 1_048_576:.1f}"

    def get_queryset(self, request: HttpRequest) -> Any:
        return super().get_queryset(request).select_related("device")

    def has_add_permission(self, request: HttpRequest) -> bool:  # noqa: ARG002
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:  # noqa: ARG002
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:  # noqa: ARG002
        """Removed by retention along with the day it describes, not one at a
        time by somebody who disliked it."""
        return False
