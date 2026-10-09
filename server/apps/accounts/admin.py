"""Admin screens for Oversee user profiles and roles."""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from django.http import HttpRequest

from apps.accounts.models import UserProfile
from apps.accounts.services import set_role


@admin.register(UserProfile)
class UserProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "organization", "role", "display_timezone", "enabled")
    list_filter = ("organization", "role")
    search_fields = ("user__username", "user__email")
    readonly_fields = ("created_at",)

    @admin.display(boolean=True, description="Enabled")
    def enabled(self, obj: UserProfile) -> bool:
        return obj.is_enabled

    def save_model(self, request: HttpRequest, obj: UserProfile, form: Any, change: bool) -> None:
        """Route a role change through set_role.

        Saving the field directly would leave Django's is_staff flag pointing
        at the old role, so a demoted administrator would keep the admin site
        open. set_role changes both together.
        """
        role_changed = change and "role" in getattr(form, "changed_data", [])
        if role_changed:
            new_role = obj.role
            # Re-read so the rest of the form's edits are not lost.
            super().save_model(request, obj, form, change)
            set_role(obj, new_role)
            return
        super().save_model(request, obj, form, change)
