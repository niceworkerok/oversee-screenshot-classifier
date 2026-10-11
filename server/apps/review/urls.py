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
    path("wall/", views.live_wall, name="wall"),
    path("device/<uuid:device_id>/", views.device_day, name="device-day"),
    # Before the day route below, and it has to stay there. A day is matched
    # as any string, deliberately, so that a mistyped date shows today rather
    # than a stack trace — which means it would otherwise swallow "live" and
    # quietly render the day page instead. The tests caught exactly that.
    #
    # A separate route from the screenshots above because it is a separate
    # stream: never part of history, and logged as watching rather than as
    # opening a record.
    path("device/<uuid:device_id>/live/", views.live_frame_image, name="live-frame"),
    path("device/<uuid:device_id>/<str:day>/", views.device_day, name="device-day-on"),
    # The only route to a screenshot's bytes. MEDIA_ROOT is not served, so
    # there is no second way in that skips the access log.
    path(
        "screenshot/<uuid:screenshot_id>/<str:variant>/",
        views.screenshot_image,
        name="screenshot",
    ),
]
