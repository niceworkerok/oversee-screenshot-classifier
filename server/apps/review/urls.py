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
    # The supervisor says what each developer is called, because that name is
    # the label on somebody's working day.
    path("users/", views.users, name="users"),
    # Two small reads the page makes of itself: which days of a month hold
    # anything, and how much today holds right now. Both exist so the page
    # can stay current without re-fetching two hundred frames to find out
    # that nothing changed.
    path("days/", views.day_counts, name="day-counts"),
    path("pulse/", views.pulse, name="pulse"),
    # Deleting captures: one or several chosen, a whole day, or everything
    # older than N days. POST only, scoped, and audited before the pictures go
    # (FR-R8, constitution P2).
    path("delete/", views.delete_captures, name="delete-captures"),
    path("delete-day/", views.delete_day, name="delete-day"),
    path("delete-older/", views.delete_older, name="delete-older"),
    # The only route to a screenshot's bytes. MEDIA_ROOT is not served, so
    # there is no second way in that skips the access log.
    path(
        "screenshot/<uuid:screenshot_id>/<str:variant>/",
        views.screenshot_image,
        name="screenshot",
    ),
]
