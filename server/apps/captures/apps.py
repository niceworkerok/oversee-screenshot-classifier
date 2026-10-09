"""App config for captures and live frames."""

from __future__ import annotations

from django.apps import AppConfig


class CapturesConfig(AppConfig):
    name = "apps.captures"
    label = "captures"
    verbose_name = "Captures"
