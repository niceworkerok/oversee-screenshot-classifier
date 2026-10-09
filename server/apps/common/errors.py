"""The API error contract.

Errors are returned as RFC 9457 problem documents. Every one carries a stable
machine-readable `code`, because the Windows agent branches on these: it must
tell "stop capturing, this device is revoked" apart from "retry in a minute,
you are being throttled" without parsing English.

The code is the contract. HTTP statuses can be ambiguous (403 covers several
unrelated situations) and wording changes freely, so the agent is written
against `code` and nothing else. Adding a code means adding a row to
ERROR_SPECS and a branch to the agent; changing an existing one is a breaking
change to the client.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import structlog
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from rest_framework import exceptions as drf_exceptions
from rest_framework import status as http
from rest_framework.response import Response

logger = structlog.get_logger("oversee.errors")

PROBLEM_CONTENT_TYPE = "application/problem+json"

# RFC 9457 wants `type` to be a URI. A urn: is used rather than an https: URL
# so the document does not imply a documentation site that has to stay live and
# resolvable for the contract to hold.
PROBLEM_TYPE_PREFIX = "urn:oversee:problem:"


class ErrorCode(StrEnum):
    """Stable machine-readable error codes. Values are part of the API."""

    # Request shape
    VALIDATION_ERROR = "validation_error"
    PARSE_ERROR = "parse_error"
    UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
    NOT_ACCEPTABLE = "not_acceptable"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    NOT_FOUND = "not_found"

    # Authentication and authorisation
    AUTHENTICATION_REQUIRED = "authentication_required"
    AUTHENTICATION_FAILED = "authentication_failed"
    # S105 flags the name as a possible hardcoded password. These are error
    # code strings returned to clients, not credentials.
    TOKEN_EXPIRED = "token_expired"  # noqa: S105
    REFRESH_REUSED = "refresh_reused"
    PERMISSION_DENIED = "permission_denied"
    DEVICE_REVOKED = "device_revoked"
    CROSS_DEVICE_WRITE = "cross_device_write"
    CONSENT_REQUIRED = "consent_required"

    # Enrolment. Four codes rather than one, because an administrator helping
    # somebody enrol needs to tell a mistyped code from one that has lapsed
    # from one somebody else already used (specs/spec.md FR-A1).
    ENROLLMENT_CODE_UNKNOWN = "enrollment_code_unknown"
    ENROLLMENT_CODE_EXPIRED = "enrollment_code_expired"
    ENROLLMENT_CODE_USED = "enrollment_code_used"
    DEVICE_ALREADY_ENROLLED = "device_already_enrolled"

    # Ingest
    DIGEST_MISMATCH = "digest_mismatch"
    IMAGE_TOO_LARGE = "image_too_large"
    RATE_LIMITED = "rate_limited"
    SERVER_STORAGE_FULL = "server_storage_full"

    # Catch-all
    INTERNAL_ERROR = "internal_error"


@dataclass(frozen=True)
class ErrorSpec:
    status: int
    title: str
    # True for codes the agent should stop retrying on. Documentation for the
    # client author; the server does not act on it.
    terminal: bool = False


# The authoritative table. specs/design.md §4.5 documents the agent's required
# reaction to each of these, and a test asserts the two stay in step.
ERROR_SPECS: dict[ErrorCode, ErrorSpec] = {
    ErrorCode.VALIDATION_ERROR: ErrorSpec(
        http.HTTP_400_BAD_REQUEST, "The request body is not valid.", terminal=True
    ),
    ErrorCode.PARSE_ERROR: ErrorSpec(
        http.HTTP_400_BAD_REQUEST, "The request body could not be parsed.", terminal=True
    ),
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: ErrorSpec(
        http.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Unsupported media type.", terminal=True
    ),
    ErrorCode.NOT_ACCEPTABLE: ErrorSpec(
        http.HTTP_406_NOT_ACCEPTABLE, "No acceptable response format.", terminal=True
    ),
    ErrorCode.METHOD_NOT_ALLOWED: ErrorSpec(
        http.HTTP_405_METHOD_NOT_ALLOWED, "Method not allowed.", terminal=True
    ),
    ErrorCode.NOT_FOUND: ErrorSpec(http.HTTP_404_NOT_FOUND, "Not found.", terminal=True),
    ErrorCode.AUTHENTICATION_REQUIRED: ErrorSpec(
        http.HTTP_401_UNAUTHORIZED, "Authentication is required."
    ),
    ErrorCode.AUTHENTICATION_FAILED: ErrorSpec(
        http.HTTP_401_UNAUTHORIZED, "Authentication failed."
    ),
    ErrorCode.TOKEN_EXPIRED: ErrorSpec(http.HTTP_401_UNAUTHORIZED, "The access token has expired."),
    ErrorCode.REFRESH_REUSED: ErrorSpec(
        http.HTTP_401_UNAUTHORIZED,
        "This refresh token was already used; the device must re-enrol.",
        terminal=True,
    ),
    ErrorCode.PERMISSION_DENIED: ErrorSpec(
        http.HTTP_403_FORBIDDEN, "You do not have permission to do that.", terminal=True
    ),
    ErrorCode.DEVICE_REVOKED: ErrorSpec(
        http.HTTP_403_FORBIDDEN, "This device has been revoked.", terminal=True
    ),
    ErrorCode.CROSS_DEVICE_WRITE: ErrorSpec(
        http.HTTP_403_FORBIDDEN,
        "A device may only write its own data.",
        terminal=True,
    ),
    ErrorCode.CONSENT_REQUIRED: ErrorSpec(
        # 451 is the closest standard status: the server refuses on legal
        # grounds, because capturing before the monitored person has
        # acknowledged the disclosure is not permitted (constitution P1).
        451,
        "Monitoring disclosure has not been acknowledged.",
        terminal=True,
    ),
    ErrorCode.ENROLLMENT_CODE_UNKNOWN: ErrorSpec(
        http.HTTP_400_BAD_REQUEST,
        "That enrolment code is not recognised.",
        terminal=True,
    ),
    ErrorCode.ENROLLMENT_CODE_EXPIRED: ErrorSpec(
        http.HTTP_400_BAD_REQUEST,
        "That enrolment code has expired.",
        terminal=True,
    ),
    ErrorCode.ENROLLMENT_CODE_USED: ErrorSpec(
        http.HTTP_400_BAD_REQUEST,
        "That enrolment code has already been used.",
        terminal=True,
    ),
    ErrorCode.DEVICE_ALREADY_ENROLLED: ErrorSpec(
        # A conflict with existing state rather than a bad request: the code
        # was fine, the machine is already known.
        http.HTTP_409_CONFLICT,
        "This machine is already enrolled.",
        terminal=True,
    ),
    ErrorCode.DIGEST_MISMATCH: ErrorSpec(
        http.HTTP_409_CONFLICT, "The assembled upload does not match its declared digest."
    ),
    ErrorCode.IMAGE_TOO_LARGE: ErrorSpec(
        http.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "The image exceeds the configured size limit."
    ),
    ErrorCode.RATE_LIMITED: ErrorSpec(http.HTTP_429_TOO_MANY_REQUESTS, "Too many requests."),
    ErrorCode.SERVER_STORAGE_FULL: ErrorSpec(
        http.HTTP_507_INSUFFICIENT_STORAGE, "The server has no storage headroom."
    ),
    ErrorCode.INTERNAL_ERROR: ErrorSpec(
        http.HTTP_500_INTERNAL_SERVER_ERROR, "Something went wrong on the server."
    ),
}


class OverseeAPIError(drf_exceptions.APIException):
    """An error raised with one of our own codes.

    Status and title come from ERROR_SPECS, so a call site names the situation
    and cannot accidentally pair a code with the wrong status.
    """

    def __init__(
        self,
        code: ErrorCode,
        detail: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        spec = ERROR_SPECS[code]
        self.error_code = code
        self.status_code = spec.status
        self.retry_after = retry_after
        super().__init__(detail=detail or spec.title)


# DRF's own exceptions mapped onto our codes. Anything not listed falls through
# to INTERNAL_ERROR.
_DRF_EXCEPTION_CODES: list[tuple[type[Exception], ErrorCode]] = [
    (drf_exceptions.ValidationError, ErrorCode.VALIDATION_ERROR),
    (drf_exceptions.ParseError, ErrorCode.PARSE_ERROR),
    (drf_exceptions.UnsupportedMediaType, ErrorCode.UNSUPPORTED_MEDIA_TYPE),
    (drf_exceptions.NotAcceptable, ErrorCode.NOT_ACCEPTABLE),
    (drf_exceptions.MethodNotAllowed, ErrorCode.METHOD_NOT_ALLOWED),
    (drf_exceptions.NotFound, ErrorCode.NOT_FOUND),
    (drf_exceptions.AuthenticationFailed, ErrorCode.AUTHENTICATION_FAILED),
    (drf_exceptions.NotAuthenticated, ErrorCode.AUTHENTICATION_REQUIRED),
    (drf_exceptions.PermissionDenied, ErrorCode.PERMISSION_DENIED),
    (drf_exceptions.Throttled, ErrorCode.RATE_LIMITED),
]


def _code_for(exc: Exception) -> ErrorCode:
    if isinstance(exc, OverseeAPIError):
        return exc.error_code
    for exception_type, code in _DRF_EXCEPTION_CODES:
        if isinstance(exc, exception_type):
            return code
    return ErrorCode.INTERNAL_ERROR


def _field_errors(detail: Any) -> list[dict[str, Any]]:
    """Flatten a DRF ValidationError detail into a predictable list.

    DRF's detail is a dict, a list, or a bare string depending on how the
    serializer failed. A client should not have to handle three shapes, so it
    always becomes a list of {field, messages}.
    """
    if isinstance(detail, dict):
        return [
            {"field": str(field), "messages": [str(m) for m in _as_list(messages)]}
            for field, messages in detail.items()
        ]
    if isinstance(detail, list):
        return [{"field": "non_field_errors", "messages": [str(m) for m in detail]}]
    return [{"field": "non_field_errors", "messages": [str(detail)]}]


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _detail_text(exc: Exception, spec: ErrorSpec) -> str:
    detail = getattr(exc, "detail", None)
    if isinstance(detail, str):
        return detail
    # Dict and list details belong in `errors`, not in a flattened sentence.
    return spec.title


def _retry_after_for(exc: Exception) -> int | None:
    explicit = getattr(exc, "retry_after", None)
    if explicit:
        return int(explicit)
    wait = getattr(exc, "wait", None)  # rest_framework Throttled
    if wait:
        return int(wait) + 1
    return None


def problem_exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    """DRF EXCEPTION_HANDLER returning RFC 9457 problem documents.

    Returns None for anything that is not an API exception, so a genuine bug
    still reaches Django's error handling with its traceback intact. Dressing an
    unexpected crash up as a tidy JSON response hides the bug and leaves nothing
    to debug from.
    """
    if isinstance(exc, Http404):
        exc = drf_exceptions.NotFound()
    elif isinstance(exc, DjangoPermissionDenied):
        exc = drf_exceptions.PermissionDenied()

    if not isinstance(exc, drf_exceptions.APIException):
        return None

    code = _code_for(exc)
    spec = ERROR_SPECS[code]

    problem: dict[str, Any] = {
        "type": f"{PROBLEM_TYPE_PREFIX}{code.value}",
        "title": spec.title,
        "status": spec.status,
        "code": code.value,
        "detail": _detail_text(exc, spec),
    }

    if isinstance(exc, drf_exceptions.ValidationError):
        problem["errors"] = _field_errors(exc.detail)

    request = context.get("request")
    if request is not None:
        problem["instance"] = request.path

    headers: dict[str, str] = {}
    retry_after = _retry_after_for(exc)
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)

    if spec.status >= http.HTTP_500_INTERNAL_SERVER_ERROR:
        logger.error("api_error", code=code.value, status=spec.status)

    return Response(
        problem,
        status=spec.status,
        headers=headers,
        content_type=PROBLEM_CONTENT_TYPE,
    )
