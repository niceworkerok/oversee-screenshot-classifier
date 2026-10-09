"""Agent endpoints, mounted under /api/v1/agent/."""

from __future__ import annotations

from django.urls import path

from apps.devices import views

app_name = "agent"

urlpatterns = [
    path("enroll", views.EnrollView.as_view(), name="enroll"),
    path("policy", views.PolicyView.as_view(), name="policy"),
    path("consent", views.ConsentView.as_view(), name="consent"),
    path("heartbeat", views.HeartbeatView.as_view(), name="heartbeat"),
    path("token/refresh", views.TokenRefreshView.as_view(), name="token-refresh"),
]
