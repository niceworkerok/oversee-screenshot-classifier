"""Root URL configuration.

The agent API lives under /api/v1/agent/, the review pages at the root. Media is
never routed here: screenshot bytes are served only by an authorised view that
records the access first (specs/constitution.md P2).
"""

from __future__ import annotations

from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from django.views.generic import RedirectView

from apps.common import views as common_views

urlpatterns = [
    path("admin/", admin.site.urls),
    # The pages a supervisor reads, and the sign-in they go through. Django
    # ships the login, so there was nothing to build but the route. The review
    # pages are the whole product as far as a supervisor is concerned, so the
    # root opens them rather than returning a 404.
    path("", RedirectView.as_view(pattern_name="review:screenshots", permanent=False)),
    path("review/", include("apps.review.urls")),
    # Administration of who is who. Separate from /review/ because it is not
    # something a supervisor reads, and the view refuses them.
    path("people/", include("apps.accounts.urls")),
    path(
        "login/",
        auth_views.LoginView.as_view(template_name="review/login.html"),
        name="login",
    ),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    # Agent endpoints. Authentication is attached per view rather than here,
    # so nothing else in the project accepts a device access token.
    path("api/v1/agent/", include("apps.devices.urls")),
    path("api/v1/agent/", include("apps.captures.urls")),
    path("api/v1/agent/", include("apps.activity.urls")),
    # Unauthenticated on purpose: the reverse proxy and the container runtime
    # poll these before a session exists.
    path("healthz", common_views.healthz, name="healthz"),
    path("readyz", common_views.readyz, name="readyz"),
]
