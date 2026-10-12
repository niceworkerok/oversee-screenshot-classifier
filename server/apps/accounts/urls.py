"""Where the people pages live.

Under /people/ rather than inside /review/, because this is not something a
supervisor reads. The review pages are the product; this is its administration.
"""

from __future__ import annotations

from django.urls import path

from apps.accounts import views

app_name = "accounts"

urlpatterns = [
    path("", views.people, name="people"),
    # One account, because its four decisions are separate and two of them
    # are hard to undo. A row of a table is the wrong place for that.
    path("<int:pk>/", views.account, name="account"),
]
