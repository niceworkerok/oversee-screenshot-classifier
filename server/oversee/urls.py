"""Root URL configuration.

The API under /api/v1/ and the review SPA are mounted in later steps. Media is
never routed here: screenshot bytes are served only by an authorised view that
records the access first (specs/constitution.md P2).
"""

from __future__ import annotations

from django.contrib import admin
from django.urls import path

urlpatterns = [
    path("admin/", admin.site.urls),
]
