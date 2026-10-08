"""ASGI entrypoint, for an async server if one is introduced later."""

from __future__ import annotations

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "oversee.settings.prod")

application = get_asgi_application()
