"""Activity endpoints, mounted under /api/v1/agent/."""

from __future__ import annotations

from django.urls import path

from apps.activity import views

app_name = "activity"

urlpatterns = [
    path("events", views.ActivityBatchView.as_view(), name="events"),
]
