"""App config for the audit log."""

from __future__ import annotations

from django.apps import AppConfig


class AuditConfig(AppConfig):
    name = "apps.audit"
    label = "audit"
    verbose_name = "Audit log"

    def ready(self) -> None:
        # Importing connects the receivers. Audit has to be a leaf app for
        # this to be safe: it imports the models it watches, so nothing it
        # watches may import audit at module level.
        from apps.audit import signals  # noqa: F401
