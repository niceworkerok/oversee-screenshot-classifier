"""Capture endpoints, mounted under /api/v1/agent/."""

from __future__ import annotations

from django.urls import path

from apps.captures import views

app_name = "captures"

urlpatterns = [
    path("captures", views.CaptureUploadView.as_view(), name="upload"),
    path("live-frame", views.LiveFrameView.as_view(), name="live_frame"),
]
