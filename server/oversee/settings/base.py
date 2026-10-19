"""Settings shared by every environment.

Values come from the environment; see `.env.example` for the full list. Nothing
secret is given a default here. A missing required variable must stop startup
rather than quietly fall back to something insecure, so `prod.py` reads its
secrets with no default and django-environ raises ImproperlyConfigured.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import environ

from oversee.logging import configure_structlog, logging_config

# server/ — the directory holding manage.py.
BASE_DIR = Path(__file__).resolve().parents[2]

env = environ.Env()

# Reading an env file is a developer convenience, not a requirement.
# OVERSEE_ENV_FILE lets the test suite point at a path that does not exist, so
# a developer's local .env cannot change the outcome of a test.
_env_file = Path(env.str("OVERSEE_ENV_FILE", default=str(BASE_DIR / ".env")))
if _env_file.is_file():
    env.read_env(_env_file)

# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    # naturaltime, for "now" rather than "0 minutes ago" on the People page.
    "django.contrib.humanize",
    "django.contrib.staticfiles",
    "rest_framework",
    "axes",
    "apps.common",
    "apps.org",
    "apps.accounts",
    "apps.audit",
    "apps.devices",
    "apps.captures",
    "apps.activity",
    "apps.review",
]

MIDDLEWARE = [
    # First, so every later line in the request carries the request id and the
    # access line measures the whole request.
    "apps.common.middleware.RequestIdMiddleware",
    # Renders the dashboard in local time (the agent API stays UTC). Early, so
    # every view and template downstream sees the activated zone.
    "apps.common.middleware.DisplayTimezoneMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # WhiteNoise is added by prod.py only. In development Django's staticfiles
    # app serves assets, and WhiteNoise would just warn about a STATIC_ROOT
    # that has not been collected yet.
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Immediately after authentication, because it needs request.user to name
    # the actor on every audit row written during this request.
    "apps.audit.middleware.AuditContextMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Must stay last: it inspects the already-authenticated request.
    "axes.middleware.AxesMiddleware",
]

# AxesStandaloneBackend comes first so a locked-out account is refused before
# the password is ever checked.
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]

# ---------------------------------------------------------------------------
# Lockout after repeated failed sign-ins
#
# Every value here overrides a django-axes default, and each default was a
# separate way to brick the only account on a one-administrator server.
#
# Three attempts was the default and is simply too few for a person typing a
# password they rarely use. Worse, the count never reset on success, so three
# typos spread over three weeks locked the account on the third.
#
# No cool-off at all was the default, which made every lockout permanent and
# recoverable only by somebody with a shell on the server — who, here, is the
# person locked out. A lockout should expire on its own.
#
# Locking by IP address alone was the default, so one person's bad typing shut
# out everybody behind the same office address. Locking on the pair means a
# wrong password for one account leaves the others alone.
#
# And a failed attempt during a lockout restarted the clock by default, so
# anybody who kept trying never got out. The wait now runs down regardless.
# ---------------------------------------------------------------------------
AXES_FAILURE_LIMIT = env.int("OVERSEE_LOCKOUT_ATTEMPTS", default=10)
AXES_COOLOFF_TIME = timedelta(minutes=env.int("OVERSEE_LOCKOUT_MINUTES", default=15))
AXES_RESET_ON_SUCCESS = True
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_RESET_COOL_OFF_ON_FAILURE_DURING_LOCKOUT = False
# Says how long is left. The default response tells people to contact an
# administrator, which is wrong twice over: the lockout clears itself, and on
# this server the administrator is usually the person reading it.
AXES_LOCKOUT_TEMPLATE = "review/locked.html"

ROOT_URLCONF = "oversee.urls"
WSGI_APPLICATION = "oversee.wsgi.application"
ASGI_APPLICATION = "oversee.asgi.application"

# A themed "this form expired" page instead of Django's raw yellow CSRF screen.
# This one runs even with DEBUG on, which is the only error page a developer
# sees locally; 403/404/500 use templates/403.html and friends when DEBUG is
# off. The whole point is that a stale token looks like an expired form, not a
# broken product.
CSRF_FAILURE_VIEW = "apps.common.views.csrf_failure"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                # Whether this person may see the People link in the rail.
                "apps.accounts.context.roles",
            ],
        },
    },
]

# ---------------------------------------------------------------------------
# Database
#
# SQLite for the proof of concept (specs/design.md §1). WAL mode and a busy
# timeout matter here: several device uploads commit concurrently, and the
# default rollback journal would serialise them into "database is locked".
# IMMEDIATE transactions take the write lock up front rather than part-way in.
# ---------------------------------------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": env.str("OVERSEE_DB_PATH", default=str(BASE_DIR / "oversee.sqlite3")),
        "OPTIONS": {
            "init_command": (
                "PRAGMA journal_mode=WAL;"
                "PRAGMA synchronous=NORMAL;"
                "PRAGMA foreign_keys=ON;"
                "PRAGMA busy_timeout=5000;"
            ),
            "transaction_mode": "IMMEDIATE",
        },
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ---------------------------------------------------------------------------
# Internationalisation
#
# Everything is stored in UTC (specs/design.md NFR-11). Each capture also
# carries the device's own timezone, and the review UI renders in the
# supervisor's. Never change TIME_ZONE to a local zone.
# ---------------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# The fallback zone for the human-facing pages. Captures are stored in UTC
# (above) and the agent API stays in UTC.
#
# The pages about one workstation ignore this and read in that workstation's
# own zone instead (apps/review/clock.py), so a supervisor sees the same
# timeline wherever they connect from. This setting is what is left over: the
# sign-in page, the people list and the workstations list. Set it to an IANA
# name such as "America/New_York" to get daylight saving right; left empty,
# the server's own local time is used, which on a hosted server is UTC.
OVERSEE_DISPLAY_TIMEZONE = env.str("OVERSEE_DISPLAY_TIMEZONE", default="")

# ---------------------------------------------------------------------------
# Static and media files
#
# MEDIA_URL is deliberately not set. Screenshot bytes are never served
# statically: every read goes through an authorised view that writes an
# AccessLog row first (specs/constitution.md P2).
# ---------------------------------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_ROOT = Path(env.str("OVERSEE_MEDIA_ROOT", default=str(BASE_DIR / "media")))

# Where published agent builds are kept. Separate from MEDIA_ROOT, and served
# by a view rather than statically, so there is one route to an executable
# this server is asking people to run and it is a route the application knows
# about.
AGENT_DIST_ROOT = Path(env.str("OVERSEE_AGENT_DIST_ROOT", default=str(BASE_DIR / "agentdist")))

# ---------------------------------------------------------------------------
# Django REST Framework
#
# Authentication and permission defaults deny by default: a view must opt in
# to being public, never the reverse.
# ---------------------------------------------------------------------------
REST_FRAMEWORK = {
    # RFC 9457 problem documents with a stable machine-readable `code`, which
    # is what the Windows agent branches on (specs/design.md §4.5).
    "EXCEPTION_HANDLER": "apps.common.errors.problem_exception_handler",
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    # Enrolment is the one endpoint where an attacker has something to guess,
    # since the code is the whole credential at that moment.
    "DEFAULT_THROTTLE_RATES": {
        "enrollment": env.str("OVERSEE_ENROLLMENT_RATE", default="10/min"),
    },
}

# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Oversee-specific settings
# ---------------------------------------------------------------------------
# Ingest is refused above this disk usage, so the server degrades by rejecting
# uploads (agents keep spooling) instead of filling the volume (R2).
OVERSEE_MAX_DISK_PCT = env.int("OVERSEE_MAX_DISK_PCT", default=95)

# Which organization an enrolling machine joins when the database holds more
# than one. With a single organization this is ignored and the only one is
# used. It exists because enrolment carries no credential any more, so there
# is nothing in the request to decide it with, and guessing would silently put
# somebody's screenshots under an organization their supervisor cannot see.
# Matches the slug `manage.py setup` creates.
OVERSEE_ENROLMENT_ORG = env.str("OVERSEE_ENROLMENT_ORG", default="oversee")

# When true, image responses hand off to the reverse proxy via X-Accel-Redirect
# instead of streaming through Django. The AccessLog row is still written first.
OVERSEE_USE_PROXY_FILE_SERVING = env.bool("OVERSEE_USE_PROXY_FILE_SERVING", default=False)

# A copy of each original screenshot in S3, where the AWS classifier listens
# (apps/common/s3copy.py). Empty bucket means off, and the server behaves as
# before. The prefix must match the classifier Lambda's ORIGINALS_PREFIX.
OVERSEE_S3_BUCKET = env.str("OVERSEE_S3_BUCKET", default="")
OVERSEE_S3_PREFIX = env.str("OVERSEE_S3_PREFIX", default="assets/")
OVERSEE_S3_REGION = env.str("OVERSEE_S3_REGION", default="us-east-1")

# The shared secret the AWS pipeline sends in X-Oversee-Token when it delivers a
# classification result (apps/captures/classifications.py). Empty means every
# delivery is refused with 401, which AWS retries, so results wait in the
# results queue rather than being lost until this is set.
OVERSEE_CLASSIFIER_TOKEN = env.str("OVERSEE_CLASSIFIER_TOKEN", default="")

# Operational alerts: refresh-token reuse, disk pressure, failed retention runs.
OVERSEE_ADMIN_ALERT_EMAILS = env.list("OVERSEE_ADMIN_ALERT_EMAILS", default=[])

# How many of our own reverse proxies append to X-Forwarded-For. 0 means the
# header is ignored entirely and REMOTE_ADDR is used, which is correct when
# nothing sits in front of the application. Set it to 1 behind a single nginx.
# Everything in that header was written upstream and the entries nearest the
# client can be invented by the client, so trusting it blindly would let a
# supervisor choose the address recorded against their own screenshot views.
OVERSEE_TRUSTED_PROXY_HOPS = env.int("OVERSEE_TRUSTED_PROXY_HOPS", default=0)

# ---------------------------------------------------------------------------
# Logging
#
# JSON by default so lines are machine-readable; "console" is friendlier when
# reading them by eye during development. MEDIA_ROOT is passed in as a path to
# redact, because NFR-8 forbids writing an image path to a log.
# ---------------------------------------------------------------------------
OVERSEE_LOG_FORMAT = env.str("OVERSEE_LOG_FORMAT", default="json")
OVERSEE_LOG_LEVEL = env.str("OVERSEE_LOG_LEVEL", default="INFO")

LOGGING = logging_config(
    log_format=OVERSEE_LOG_FORMAT,
    level=OVERSEE_LOG_LEVEL,
    path_prefixes=[str(MEDIA_ROOT)],
)

configure_structlog(path_prefixes=[str(MEDIA_ROOT)])

# Where an unauthenticated visitor is sent, and where they land afterwards.
# Screenshots are behind this: the server sits on a local network, and without
# a check anyone who can reach the machine could open somebody's screen by
# typing a URL.
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "login"
