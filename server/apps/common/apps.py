"""App config for shared infrastructure.

apps.common holds things every other app depends on and that belong to no
single domain: the blob store, the task-runner seam, error handling, request-id
middleware and the health probes. It intentionally owns no models.
"""

from __future__ import annotations

from django.apps import AppConfig


class CommonConfig(AppConfig):
    name = "apps.common"
    label = "common"
    verbose_name = "Common infrastructure"
