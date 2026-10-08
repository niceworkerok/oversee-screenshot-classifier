"""Root URL configuration.

The API under /api/v1/ and the review SPA are mounted in later steps. Media is
never routed here: screenshot bytes are served only by an authorised view that
records the access first (specs/constitution.md P2).
"""

from __future__ import annotations

from django.contrib import admin
from django.urls import path

from apps.common import views as common_views

urlpatterns = [
    path("admin/", admin.site.urls),
    # Unauthenticated on purpose: the reverse proxy and the container runtime
    # poll these before a session exists.
    path("healthz", common_views.healthz, name="healthz"),
    path("readyz", common_views.readyz, name="readyz"),
]
