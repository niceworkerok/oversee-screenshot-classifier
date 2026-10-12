"""The page an administrator uses to see who is who.

Two kinds of record sit side by side here, and the difference between them is
the point. An *account* is somebody who signs in to Oversee, an administrator
or a supervisor, and is a row in Django's user table. A *workstation* is a
monitored machine, and the name beside it is whatever the person at the
keyboard typed the first time the agent ran. That name is a claim and not an
account (`apps/devices/models.py`), so the two lists are kept apart: merging
them would suggest the server knows a developer the way it knows a supervisor,
and it does not.

Only an administrator may open this page. A supervisor's job is reading
screenshots and every one of those reads is logged, so letting them rename the
person a capture is attributed to would let them edit the labels on their own
audit trail.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render

from apps.accounts.models import UserProfile
from apps.accounts.services import is_admin, profile_of
from apps.audit.models import AuditEvent
from apps.devices.models import Device

# Matches the column on Device. A longer name is a mistake rather than a
# preference, so it is refused with a message instead of being truncated into
# something nobody typed.
MAX_NAME = 100


def admin_only(view: Callable[..., HttpResponse]) -> Callable[..., HttpResponse]:
    """Refuse anyone but an administrator, without bouncing them to sign-in.

    A supervisor who lands here is already signed in, so redirecting them to
    the login page would look like their session had expired. 403 says the
    true thing: the page exists and is not theirs.
    """

    @wraps(view)
    @login_required
    def guard(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if not is_admin(request.user):
            raise PermissionDenied("Only an administrator may manage people.")
        return view(request, *args, **kwargs)

    return guard


@admin_only
def people(request: HttpRequest) -> HttpResponse:
    """Everyone the organization knows about, in two lists."""
    profile = profile_of(request.user)
    if profile is None:
        raise PermissionDenied("This account has no Oversee profile.")

    if request.method == "POST":
        return _rename(request, profile)

    accounts = (
        UserProfile.objects.filter(organization=profile.organization)
        .select_related("user")
        .order_by("role", "user__username")
    )
    devices = Device.objects.filter(organization=profile.organization).order_by(
        "registered_username", "hostname"
    )

    return render(
        request,
        "accounts/people.html",
        {
            "accounts": accounts,
            "devices": devices,
            "me": profile,
        },
    )


def _rename(request: HttpRequest, profile: UserProfile) -> HttpResponse:
    """Set the name a workstation's captures are shown under.

    The agent may only write this once; after that it is refused and told that
    an administrator can change it (`apps/devices/views.py`). This is that
    administrator. The previous name is not kept in a second column, because
    the audit log already holds every change with who made it, and a copy
    would be a second answer that could disagree with the first.
    """
    device = _device_in(request.POST.get("device", ""), profile)
    if device is None:
        messages.error(request, "That workstation is not one of yours.")
        return redirect("accounts:people")

    asked = (request.POST.get("registered_username") or "").strip()
    if len(asked) > MAX_NAME:
        messages.error(request, f"A name can be at most {MAX_NAME} characters.")
        return redirect("accounts:people")

    was = device.registered_username
    if asked == was:
        return redirect("accounts:people")

    device.registered_username = asked
    device.save(update_fields=["registered_username"])
    AuditEvent.objects.record(
        "device.identity_changed",
        target=device,
        detail={"from": was, "to": asked, "by": "administrator"},
    )

    shown = asked or device.hostname
    messages.success(request, f"That workstation now reads as {shown}.")
    return redirect("accounts:people")


def _device_in(asked: str, profile: UserProfile) -> Device | None:
    """One of this organization's devices, by id.

    Scoped in the query rather than checked afterwards, so a guessed id from
    another organization is a miss and not a disclosure. A malformed id is the
    same miss: Django raises on a value that is not a UUID, and a person
    editing a form field should get a message rather than a 500.

    Django's own ValidationError, not ValueError. Filtering a UUID column on
    "not-a-uuid" raises the former, which is not a subclass of the latter, so
    the obvious except caught nothing. Found by trying it.
    """
    if not asked:
        return None
    try:
        return Device.objects.filter(pk=asked, organization=profile.organization).first()
    except (ValidationError, ValueError, TypeError):
        return None
