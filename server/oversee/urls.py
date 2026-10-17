"""Root URL configuration.

The agent API lives under /api/v1/agent/, the review pages at the root. Media is
never routed here: screenshot bytes are served only by an authorised view that
records the access first (specs/constitution.md P2).
"""

from __future__ import annotations

from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from apps.accounts import views as account_views
from apps.captures import classifications
from apps.common import views as common_views
from apps.devices import downloads

urlpatterns = [
    path("admin/", admin.site.urls),
    # Signing in lands here, and where it goes next depends on the role: a
    # supervisor monitors, an administrator manages accounts, and sending
    # either of them to the other's page would answer 403 on the first screen
    # after sign-in.
    path("", account_views.home, name="home"),
    path("review/", include("apps.review.urls")),
    # Administration of who is who. Separate from /review/ because it is not
    # something a supervisor reads, and the view refuses them.
    path("people/", include("apps.accounts.urls")),
    # Open, with no sign-in. The people who need the agent do not have
    # accounts, and enrolment is already open, so this adds no door that was
    # not already there.
    path("download/", downloads.download_page, name="agent-download-page"),
    path("download/agent/", downloads.download_file, name="agent-download"),
    path(
        "login/",
        # redirect_authenticated_user, because the default is to show the form
        # to somebody who is already signed in. They would type a password they
        # did not need, and a wrong one would log them out of a working session.
        auth_views.LoginView.as_view(
            template_name="review/login.html",
            redirect_authenticated_user=True,
        ),
        name="login",
    ),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    # Agent endpoints. Authentication is attached per view rather than here,
    # so nothing else in the project accepts a device access token.
    path("api/v1/agent/", include("apps.devices.urls")),
    path("api/v1/agent/", include("apps.captures.urls")),
    path("api/v1/agent/", include("apps.activity.urls")),
    # Classification results, posted by AWS with a shared token rather than by
    # an agent or a person (apps/captures/classifications.py).
    path(
        "api/v1/classifier/results",
        classifications.receive_result,
        name="classifier-results",
    ),
    # Unauthenticated on purpose: the reverse proxy and the container runtime
    # poll these before a session exists.
    path("healthz", common_views.healthz, name="healthz"),
    path("readyz", common_views.readyz, name="readyz"),
]
