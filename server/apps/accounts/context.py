"""What every page needs to know about who is reading it.

Only one thing so far, and it exists because the navigation rail is in the
shared layout. Without this, every view that renders a page would have to
remember to say whether this person is an administrator, and the first one
that forgot would quietly hide the People link from somebody who has it.

Deliberately not read from Django's is_staff flag in the template. That flag
follows the Oversee role for anyone who has a profile, but a superuser made
with createsuperuser has it without being an Oversee administrator, and would
be shown a link to a page that then refuses them.
"""

from __future__ import annotations

from typing import Any

from django.http import HttpRequest

from apps.accounts.services import is_admin


def roles(request: HttpRequest) -> dict[str, Any]:
    return {"is_admin": is_admin(getattr(request, "user", None))}
