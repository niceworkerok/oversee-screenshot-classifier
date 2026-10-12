"""Agent endpoints, mounted under /api/v1/agent/."""

from __future__ import annotations

from django.urls import path

from apps.devices import views

app_name = "agent"

urlpatterns = [
    path("enroll", views.EnrollView.as_view(), name="enroll"),
    path("policy", views.PolicyView.as_view(), name="policy"),
    path("heartbeat", views.HeartbeatView.as_view(), name="heartbeat"),
    path("identity", views.IdentityView.as_view(), name="identity"),
    # Polled by the keeper a few times a minute to learn whether a supervisor
    # has paused this machine.
    path("state", views.StateView.as_view(), name="state"),
]
