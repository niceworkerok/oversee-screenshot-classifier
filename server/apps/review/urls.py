"""Where the review pages live.

Under /review/ rather than at the root, so the agent API, the admin site and
these cannot collide as any of them grows.
"""

from __future__ import annotations

from django.urls import path

from apps.review import views

app_name = "review"

urlpatterns = [
    path("", views.device_list, name="devices"),
    path("device/<uuid:device_id>/", views.device_day, name="device-day"),
    path("device/<uuid:device_id>/<str:day>/", views.device_day, name="device-day-on"),
    # The only route to a screenshot's bytes. MEDIA_ROOT is not served, so
    # there is no second way in that skips the access log.
    path(
        "screenshot/<uuid:screenshot_id>/<str:variant>/",
        views.screenshot_image,
        name="screenshot",
    ),
]
