"""What every page needs to know about who is reading it.

Which role, and it exists because the navigation rail is in the shared
layout. Without this, every view that renders a page would have to remember to
say what this person is, and the first one that forgot would quietly hide a
link from somebody who has it.

Deliberately not read from Django's is_staff flag in the template. That flag
follows the Oversee role for anyone who has a profile, but a superuser made
with createsuperuser has it without being an Oversee administrator, and would
be shown a link to a page that then refuses them.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest

from apps.accounts.services import is_admin, is_supervisor


def roles(request: HttpRequest) -> dict[str, Any]:
    who = getattr(request, "user", None)
    return {"is_admin": is_admin(who), "is_supervisor": is_supervisor(who)}
