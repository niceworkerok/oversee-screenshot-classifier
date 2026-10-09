"""Structured logging configuration.

Every log line is one JSON object carrying a request id, so a single capture can
be traced from the Windows agent through to the server (specs/spec.md NFR-9).

Redaction is part of the pipeline rather than a reviewer's responsibility.
NFR-8 forbids writing a secret, a token, or an image path to a log, and the
only reliable way to honour that is to strip them on the way out, in every
line, whoever wrote the call.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

import structlog

REDACTED = "[redacted]"
REDACTED_PATH = "[media-path]"

# Any key whose name contains one of these loses its value entirely. Substring
# matching is deliberate: it catches access_token, refresh_token_hash,
# device_secret and HTTP_AUTHORIZATION without listing each one.
SENSITIVE_KEY_PARTS: frozenset[str] = frozenset(
    {
        "token",
        "secret",
        "password",
        "passwd",
        "authorization",
        "credential",
        "api_key",
        "apikey",
        "cookie",
        "session_key",
        "enrollment_code",
        "private_key",
    }
)

# Key names ending in one of these are identifiers, not credentials, and are
# left alone even when they also contain a word from the list above. A primary
# key called token_id carries no secret, and redacting it would remove the one
# field that makes a failed enrolment traceable.
IDENTIFIER_KEY_SUFFIXES: tuple[str, ...] = ("_id", "_pk", "_ids", "_count", "_version")

# A JSON Web Token is unmistakable, so it is stripped out of any string value
# wherever it appears, including inside a longer message.
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]+")

# "Bearer <anything>" in free text, e.g. a copied-in request header.
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")

# Deliberately NOT redacted: long hex strings. SHA-256 digests identify blobs
# and uploads and are logged on purpose; blanket "looks random, must be secret"
# matching would destroy them and make ingest problems undiagnosable.

_MAX_DEPTH = 4


class SecretRedactor:
    """A structlog processor that removes secrets and image paths from events.

    Configured with the path prefixes to hide, so the same class works for
    MEDIA_ROOT in production and a temporary directory in a test.
    """

    def __init__(
        self,
        sensitive_key_parts: Iterable[str] = SENSITIVE_KEY_PARTS,
        path_prefixes: Iterable[str] = (),
    ) -> None:
        self._key_parts = tuple(part.lower() for part in sensitive_key_parts)
        # Longest first, so a nested prefix matches before its parent.
        self._path_prefixes = tuple(
            sorted((str(p) for p in path_prefixes if p), key=len, reverse=True)
        )

    def __call__(
        self,
        logger: Any,  # noqa: ARG002 - structlog processor signature
        method_name: str,  # noqa: ARG002
        event_dict: dict[str, Any],
    ) -> dict[str, Any]:
        return self._scrub_mapping(event_dict, depth=0)

    def _is_sensitive_key(self, key: str) -> bool:
        lowered = key.lower()
        if lowered.endswith(IDENTIFIER_KEY_SUFFIXES):
            return False
        return any(part in lowered for part in self._key_parts)

    def _scrub_mapping(self, data: Mapping[str, Any], depth: int) -> dict[str, Any]:
        return {
            key: REDACTED if self._is_sensitive_key(str(key)) else self._scrub(value, depth)
            for key, value in data.items()
        }

    def _scrub(self, value: Any, depth: int) -> Any:
        if depth >= _MAX_DEPTH:
            return value
        if isinstance(value, str):
            return self._scrub_string(value)
        if isinstance(value, Mapping):
            return self._scrub_mapping(value, depth + 1)
        if isinstance(value, list | tuple | set):
            scrubbed = [self._scrub(item, depth + 1) for item in value]
            return type(value)(scrubbed) if isinstance(value, list | tuple) else set(scrubbed)
        return value

    def _scrub_string(self, value: str) -> str:
        for prefix in self._path_prefixes:
            if value.startswith(prefix):
                return REDACTED_PATH
        value = _JWT.sub(REDACTED, value)
        return _BEARER.sub(REDACTED, value)


def shared_processors(path_prefixes: Iterable[str] = ()) -> list[Any]:
    """Processors applied to structlog and to stdlib logging alike."""
    return [
        # Pulls in whatever the request middleware bound, chiefly request_id.
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        SecretRedactor(path_prefixes=path_prefixes),
    ]


def _renderer(log_format: str) -> Any:
    if log_format == "console":
        return structlog.dev.ConsoleRenderer()
    return structlog.processors.JSONRenderer()


def configure_structlog(path_prefixes: Iterable[str] = ()) -> None:
    """Point structlog at stdlib logging so there is a single output path.

    There is no log_format argument here on purpose: every event is handed to
    stdlib logging, so the renderer is chosen once, by logging_config.
    """
    structlog.configure(
        processors=[
            *shared_processors(path_prefixes),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )


def logging_config(
    log_format: str = "json",
    level: str = "INFO",
    path_prefixes: Iterable[str] = (),
) -> dict[str, Any]:
    """Django's LOGGING dict, rendering Django's own loggers through structlog.

    foreign_pre_chain is what makes messages from Django, DRF and third-party
    libraries come out in the same shape as our own, instead of two formats
    interleaved in one stream.
    """
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "structured": {
                "()": structlog.stdlib.ProcessorFormatter,
                "processors": [
                    structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                    _renderer(log_format),
                ],
                "foreign_pre_chain": shared_processors(path_prefixes),
            },
        },
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "formatter": "structured",
            },
        },
        "root": {
            "handlers": ["console"],
            "level": level,
        },
        "loggers": {
            # The access line comes from our middleware with route, status and
            # latency on it, so Django's duplicate of it is silenced.
            "django.server": {"handlers": ["console"], "level": "WARNING", "propagate": False},
            "django.request": {"handlers": ["console"], "level": "WARNING", "propagate": False},
            "django.db.backends": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        },
    }
