"""App config for organizations and capture policies."""

from __future__ import annotations

from django.apps import AppConfig


class OrgConfig(AppConfig):
    name = "apps.org"
    label = "org"
    verbose_name = "Organizations and policies"
