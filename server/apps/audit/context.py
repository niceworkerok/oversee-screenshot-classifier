"""Who is acting, for the duration of one request.

An audit row has to name a person, an address and a request, but the code that
changes a policy is several layers away from the HTTP request that asked for
it. Threading an actor through every function would mean every caller could
forget, and the one that forgot would write an anonymous audit row.

So the actor is bound once per request and read wherever a row is written.
Context variables, not thread locals: they are the right scope under async
views too, and each task gets its own copy rather than inheriting whatever the
worker thread last handled.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apps.accounts.models import UserProfile

_actor: ContextVar[Any | None] = ContextVar("oversee_audit_actor", default=None)
_source_ip: ContextVar[str | None] = ContextVar("oversee_audit_source_ip", default=None)
_request_id: ContextVar[str] = ContextVar("oversee_audit_request_id", default="")


@dataclass(frozen=True)
class AuditContext:
    actor: UserProfile | None = None
    source_ip: str | None = None
    request_id: str = ""


def bind_audit_context(
    *,
    actor: UserProfile | None = None,
    source_ip: str | None = None,
    request_id: str = "",
) -> None:
    _actor.set(actor)
    _source_ip.set(source_ip)
    _request_id.set(request_id)


def clear_audit_context() -> None:
    """Reset to the system actor.

    Called on every request exit. Worker threads are reused, so a leftover
    actor would be recorded as having made somebody else's change.
    """
    _actor.set(None)
    _source_ip.set(None)
    _request_id.set("")


def current_audit_context() -> AuditContext:
    """The actor for the work in hand.

    All three fields empty is a legitimate answer, not a missing value: it
    means a management command, a migration or the test suite is acting, and
    the row is attributed to the system.
    """
    return AuditContext(
        actor=_actor.get(),
        source_ip=_source_ip.get(),
        request_id=_request_id.get(),
    )
