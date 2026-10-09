"""Development settings.

Convenient defaults only. Nothing here is safe for a real deployment, which is
why production lives in a separate module that shares no defaults with this one.
"""

from __future__ import annotations

from .base import *

DEBUG = True

# A fixed throwaway key keeps local sessions valid across restarts. Production
# reads OVERSEE_SECRET_KEY with no default and refuses to start without it.
SECRET_KEY = env.str(
    "OVERSEE_SECRET_KEY",
    default="django-insecure-local-development-only-key-0123456789abcdef",
)

ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]

# The Vite dev server runs on a different port, so the SPA's session requests
# need their origin trusted for CSRF.
CSRF_TRUSTED_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
