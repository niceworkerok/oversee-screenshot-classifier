"""Development settings.

Convenient defaults only. Nothing here is safe for a real deployment, which is
why production lives in a separate module that shares no defaults with this one.
"""

from __future__ import annotations

from datetime import timedelta

from .base import *

DEBUG = True

# A fixed throwaway key keeps local sessions valid across restarts. Production
# reads OVERSEE_SECRET_KEY with no default and refuses to start without it.
SECRET_KEY = env.str(
    "OVERSEE_SECRET_KEY",
    default="django-insecure-local-development-only-key-0123456789abcdef",
)

# Any host, because in development the server is also reached from the office
# LAN by whatever IP DHCP gave this PC, and that address changes. Safe only
# because this is the development module — production reads a fixed allow-list
# from OVERSEE_ALLOWED_HOSTS with no default and refuses to start without it.
ALLOWED_HOSTS = ["*"]

# The Vite dev server runs on a different port, so the SPA's session requests
# need their origin trusted for CSRF.
CSRF_TRUSTED_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# Lockout, loosened for development. The production values in base.py are
# deliberate; these exist because the person typing here is also the person
# who would have to unlock it, and a fifteen-minute wait while testing a login
# page is time spent waiting for your own software.
AXES_FAILURE_LIMIT = 25
AXES_COOLOFF_TIME = timedelta(minutes=1)
