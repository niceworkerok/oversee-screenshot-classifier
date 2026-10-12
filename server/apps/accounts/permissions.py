"""Who may open which page.

Two roles that do not overlap, which is the whole shape of this product's
permissions and the reason these are two decorators rather than one with an
argument. An administrator manages accounts and never looks at anybody's
screen. A supervisor does the monitoring: reads screenshots and says what each
workstation is called. Neither can do the other's job, so neither can quietly
grow into it.

Refused with 403 rather than redirected to sign-in. Somebody who lands on the
wrong page is already signed in, so bouncing them to the login form would look
like their session had expired and send them round in a circle.

Every protected page is also marked never-cache. Without that header a browser
is entitled to keep the page and hand it back when somebody presses Back after
signing out, which showed a signed-out person a full page of accounts. The
session really had ended — nothing could be clicked — but a page of names and
roles was on screen, and on a shared machine that is a disclosure.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any, TypeVar, cast

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponseBase
from django.views.decorators.cache import never_cache

from apps.accounts.services import is_admin, is_supervisor

# Bound to HttpResponseBase, not HttpResponse: the views that serve image
# bytes return FileResponse, which descends from StreamingHttpResponse and is
# not an HttpResponse at all. A decorator typed to the narrower one refused
# to be applied to exactly the views that most need guarding.
View = TypeVar("View", bound=Callable[..., HttpResponseBase])


def _only(allowed: Callable[[Any], bool], refusal: str) -> Callable[[View], View]:
    def decorate(view: View) -> View:
        @wraps(view)
        @never_cache
        @login_required
        def guard(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
            if not allowed(request.user):
                raise PermissionDenied(refusal)
            return view(request, *args, **kwargs)

        # cast, because wraps copies the name but not the signature, and the
        # point of the TypeVar is that each view keeps its own.
        return cast(View, guard)

    return decorate


admin_only = _only(is_admin, "Only an administrator may manage accounts.")

supervisor_only = _only(is_supervisor, "Only a supervisor may monitor workstations.")

# The one thing both roles decide. How often the agent takes a picture is the
# single setting that is simultaneously an operational question for whoever
# watches the screens and a policy question for whoever runs the organization,
# so neither role owns it alone.
admin_or_supervisor = _only(
    lambda user: is_admin(user) or is_supervisor(user),
    "Only an administrator or a supervisor may change capture settings.",
)
