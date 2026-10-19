"""Request-scoped logging context.

Every request gets an id that is bound into the logging context, echoed back in
a response header, and written on one access line with the route, status and
latency. That id is what lets a single capture be followed from the agent's own
log through to the server's (specs/spec.md NFR-9).
"""

from __future__ import annotations

import datetime
import re
import time
import uuid
from collections.abc import Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import structlog
from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.utils import timezone

logger = structlog.get_logger("oversee.request")

REQUEST_ID_HEADER = "X-Request-Id"

# An inbound id is attacker-controlled text that lands in our logs, so only a
# conservative shape is accepted. Anything else is replaced rather than
# rejected: a malformed header should not fail a capture upload.
_SAFE_REQUEST_ID = re.compile(r"\A[A-Za-z0-9._-]{8,64}\Z")


def _incoming_request_id(request: HttpRequest) -> str | None:
    candidate = request.headers.get(REQUEST_ID_HEADER, "").strip()
    if candidate and _SAFE_REQUEST_ID.match(candidate):
        return candidate
    return None


class RequestIdMiddleware:
    """Bind a request id for the duration of the request and log the outcome."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        request_id = _incoming_request_id(request) or uuid.uuid4().hex
        request.request_id = request_id  # type: ignore[attr-defined]

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)

        started = time.perf_counter()
        try:
            try:
                response = self.get_response(request)
            except Exception:
                # Django's handler logs the exception itself; this line records
                # that the request ended, and how long it took to get there.
                logger.exception(
                    "http_request_failed",
                    method=request.method,
                    route=_route_of(request),
                    latency_ms=_elapsed_ms(started),
                )
                raise

            response[REQUEST_ID_HEADER] = request_id
            logger.info(
                "http_request",
                # Also bound as a context variable above, which is what puts it
                # on every other line in this request. It is repeated here so
                # the access line carries it regardless of how the processor
                # chain is configured.
                request_id=request_id,
                method=request.method,
                route=_route_of(request),
                status=response.status_code,
                latency_ms=_elapsed_ms(started),
            )
            return response
        finally:
            # Cleared on every path. Worker threads are reused, so a leftover
            # request id would be stamped onto an unrelated request's logs.
            structlog.contextvars.clear_contextvars()


class DisplayTimezoneMiddleware:
    """Pick a clock for the human-facing pages.

    Times are stored in UTC and the agent API stays in UTC. Only the pages
    people read are switched to a local clock.

    This sets the fallback. The pages about one workstation replace it with
    that workstation's own zone, in `apps/review/clock.py`, so a day reads the
    same from any country. What is left for this middleware is the pages that
    are not about a single machine: signing in, the people list and the
    workstations list.

    OVERSEE_DISPLAY_TIMEZONE pins that fallback by IANA name, which also gets
    daylight saving right. With none set, the server's own current local offset
    is used, which on a hosted server means UTC.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        # The agent API speaks UTC; only the pages people read are localised.
        if request.path.startswith("/api/"):
            return self.get_response(request)
        timezone.activate(_display_zone())
        try:
            return self.get_response(request)
        finally:
            timezone.deactivate()


def _display_zone() -> datetime.tzinfo:
    """The zone the dashboard renders in: the pinned one, or this PC's own."""
    configured = settings.OVERSEE_DISPLAY_TIMEZONE
    if configured:
        try:
            return ZoneInfo(configured)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("display_timezone_unknown", name=configured)
    # Nothing pinned: the server's current local time, so the dashboard matches
    # the clock on this machine.
    return datetime.datetime.now().astimezone().tzinfo or datetime.UTC


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


def _route_of(request: HttpRequest) -> str:
    """The URL pattern, not the concrete path.

    `/review/screenshots/<uuid>/image` rather than the real id, so routine
    access logging does not accumulate a second, unaudited record of which
    screenshots were looked at (specs/constitution.md P2).
    """
    match = getattr(request, "resolver_match", None)
    if match is not None and match.route:
        return str(match.route)
    return "<unmatched>"
