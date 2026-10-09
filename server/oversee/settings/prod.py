"""Production settings.

SECRET_KEY and ALLOWED_HOSTS are read with no default on purpose: if either is
missing, django-environ raises ImproperlyConfigured and the process stops. A
monitoring server that silently starts with a development key would be worse
than one that refuses to start at all.
"""

from __future__ import annotations

from .base import *

DEBUG = False

SECRET_KEY = env.str("OVERSEE_SECRET_KEY")
ALLOWED_HOSTS = env.list("OVERSEE_ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env.list("OVERSEE_CSRF_TRUSTED_ORIGINS", default=[])

# ---------------------------------------------------------------------------
# Transport security
#
# TLS is terminated by the reverse proxy, which forwards the original scheme.
# The agent rejects untrusted certificates with no override (spec.md NFR-7), so
# anything less than a correct HTTPS setup breaks ingest outright.
# ---------------------------------------------------------------------------
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_HSTS_SECONDS = 31_536_000  # one year
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

# ---------------------------------------------------------------------------
# Cookies
#
# CSRF_COOKIE_HTTPONLY stays false by design: the review SPA reads the cookie to
# echo it back in the X-CSRFToken header. The session cookie is HttpOnly, so a
# readable CSRF token does not expose the session itself.
# ---------------------------------------------------------------------------
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_HTTPONLY = False
X_FRAME_OPTIONS = "DENY"

# WhiteNoise serves the collected admin and SPA assets, immediately after
# SecurityMiddleware so redirects and HSTS still apply to them.
_security_index = MIDDLEWARE.index("django.middleware.security.SecurityMiddleware")
MIDDLEWARE = [
    *MIDDLEWARE[: _security_index + 1],
    "whitenoise.middleware.WhiteNoiseMiddleware",
    *MIDDLEWARE[_security_index + 1 :],
]

# Hashed, compressed static assets for the built SPA.
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}
