"""Root URL configuration.

The API under /api/v1/ and the review SPA are mounted in later steps. Media is
never routed here: screenshot bytes are served only by an authorised view that
records the access first (specs/constitution.md P2).
"""

from __future__ import annotations

from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from apps.common import views as common_views

urlpatterns = [
    path("admin/", admin.site.urls),
    # Agent endpoints. Authentication is attached per view rather than here,
    # so nothing else in the project accepts a device access token.
    path("api/v1/agent/", include("apps.devices.urls")),
    path("api/v1/agent/", include("apps.captures.urls")),
    path("api/v1/agent/", include("apps.activity.urls")),
    # The contract the C# client is generated from. Served as well as committed
    # to server/openapi/schema.json, so an operator can see what the server in
    # front of them actually accepts rather than what a file in git says.
    path("api/schema", SpectacularAPIView.as_view(), name="schema"),
    path(
        "api/docs",
        SpectacularSwaggerView.as_view(url_name="schema"),
        name="api-docs",
    ),
    # Unauthenticated on purpose: the reverse proxy and the container runtime
    # poll these before a session exists.
    path("healthz", common_views.healthz, name="healthz"),
    path("readyz", common_views.readyz, name="readyz"),
]
