"""Bind the acting person to the request, for the audit log.

Anything that writes an audit row reads the actor from here, so this is the
only place that has to get it right.
"""

from __future__ import annotations

from collections.abc import Callable

import structlog
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_ipv46_address
from django.http import HttpRequest, HttpResponse

from apps.accounts.services import profile_of
from apps.audit.context import bind_audit_context, clear_audit_context

logger = structlog.get_logger("oversee.audit")

FORWARDED_FOR_HEADER = "X-Forwarded-For"


def client_ip(request: HttpRequest) -> str | None:
    """The caller's address, trusting only as many proxy hops as configured.

    REMOTE_ADDR is the only address the server observes directly. Everything in
    X-Forwarded-For was written by something upstream, and the entries nearest
    the client can be invented by the client itself. So the header is ignored
    unless OVERSEE_TRUSTED_PROXY_HOPS says how many of our own proxies append
    to it, and then only the entry that our outermost trusted proxy saw is
    used.

    Getting this wrong matters: the address recorded against "who viewed this
    screenshot" would be whatever the viewer chose to claim.
    """
    remote_addr = request.META.get("REMOTE_ADDR") or None
    hops = int(getattr(settings, "OVERSEE_TRUSTED_PROXY_HOPS", 0))

    if hops <= 0:
        return _valid_ip(remote_addr)

    forwarded = request.headers.get(FORWARDED_FOR_HEADER, "")
    parts = [part.strip() for part in forwarded.split(",") if part.strip()]
    if len(parts) < hops:
        # Fewer hops than configured means the request did not come through
        # the expected chain. Fall back rather than trust a short list.
        return _valid_ip(remote_addr)

    return _valid_ip(parts[-hops]) or _valid_ip(remote_addr)


def _valid_ip(value: str | None) -> str | None:
    """Drop anything that is not an address.

    An audit row with no address is honest; one that fails to save because of
    a malformed header would lose the whole event.
    """
    if not value:
        return None
    try:
        validate_ipv46_address(value)
    except ValidationError:
        logger.warning("audit_discarded_malformed_ip")
        return None
    return value


class AuditContextMiddleware:
    """Make the acting person available for the duration of the request.

    Must run after AuthenticationMiddleware, which is what puts request.user
    in place, and after RequestIdMiddleware, which assigns the id that ties an
    audit row to its log lines.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        bind_audit_context(
            actor=profile_of(getattr(request, "user", None)),
            source_ip=client_ip(request),
            request_id=str(getattr(request, "request_id", "")),
        )
        try:
            return self.get_response(request)
        finally:
            # Cleared on every path. Worker threads are reused, so a leftover
            # actor would be recorded as having made somebody else's change.
            clear_audit_context()
