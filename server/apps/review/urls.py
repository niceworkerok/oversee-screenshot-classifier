"""Where the review pages live.

Under /review/ rather than at the root, so the agent API, the admin site and
these cannot collide as any of them grows.
"""

from __future__ import annotations

from django.urls import path

from apps.review import views

app_name = "review"

urlpatterns = [
    # The product. Person and day come from the query string, because the
    # question is always "who, on what day" and never "which device id".
    path("", views.screenshots, name="screenshots"),
    path("wall/", views.live_wall, name="wall"),
    # The supervisor says what each machine is called, because that name is
    # the label on somebody's working day.
    path("workstations/", views.workstations, name="workstations"),
    # Two small reads the page makes of itself: which days of a month hold
    # anything, and how much today holds right now. Both exist so the page
    # can stay current without re-fetching two hundred frames to find out
    # that nothing changed.
    path("days/", views.day_counts, name="day-counts"),
    path("pulse/", views.pulse, name="pulse"),
    # A separate route from the screenshots below because it is a separate
    # stream: never part of history, and logged as watching rather than as
    # opening a record.
    path("device/<uuid:device_id>/live/", views.live_frame_image, name="live-frame"),
    # The only route to a screenshot's bytes. MEDIA_ROOT is not served, so
    # there is no second way in that skips the access log.
    path(
        "screenshot/<uuid:screenshot_id>/<str:variant>/",
        views.screenshot_image,
        name="screenshot",
    ),
]
