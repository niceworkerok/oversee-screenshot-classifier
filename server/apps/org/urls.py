"""Settings that belong to the organization rather than to a person.

One page so far. It sits outside both /review/ and /people/ because it is the
one thing neither role owns alone.
"""

from __future__ import annotations

from django.urls import path

from apps.org import views

app_name = "org"

urlpatterns = [
    path("", views.capture, name="capture"),
]
