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
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render

from apps.accounts.forms import NewAccountForm, NewPasswordForm, ProfileForm
from apps.accounts.models import UserProfile
from apps.accounts.services import (
    LastAdministratorError,
    create_account,
    is_admin,
    profile_of,
    set_enabled,
    set_role,
)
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

    adding = NewAccountForm()
    if request.method == "POST":
        if request.POST.get("action") == "create":
            adding = NewAccountForm(request.POST)
            if adding.is_valid():
                return _create(request, profile, adding)
        else:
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
            "adding": adding,
            # The form only reappears open when it has something to say.
            # Otherwise it stays folded away and the page leads with the list.
            "adding_open": adding.is_bound,
        },
    )


def _create(request: HttpRequest, profile: UserProfile, form: NewAccountForm) -> HttpResponse:
    """Make an account. The audit row comes from the profile signal."""
    made = create_account(
        username=form.cleaned_data["username"],
        password=form.cleaned_data["password"],
        organization=profile.organization,
        role=form.cleaned_data["role"],
        display_timezone=form.cleaned_data["display_timezone"],
    )
    messages.success(
        request,
        f"{made.user.get_username()} can now sign in as a {made.get_role_display().lower()}.",
    )
    return redirect("accounts:people")


@admin_only
def account(request: HttpRequest, pk: int) -> HttpResponse:
    """One account: its role, its timezone, whether it works, its password.

    A page of its own rather than four forms crammed into a table row. These
    are separate decisions and two of them are hard to undo, so each gets its
    own button and its own confirmation message.
    """
    me = profile_of(request.user)
    if me is None:
        raise PermissionDenied("This account has no Oversee profile.")

    subject = (
        UserProfile.objects.filter(pk=pk, organization=me.organization)
        .select_related("user", "organization")
        .first()
    )
    if subject is None:
        raise Http404("No such account in this organization.")

    details = ProfileForm(
        initial={"role": subject.role, "display_timezone": subject.display_timezone}
    )
    password = NewPasswordForm()

    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "details":
            details = ProfileForm(request.POST)
            if details.is_valid():
                return _save_details(request, me, subject, details)
        elif action == "password":
            password = NewPasswordForm(request.POST)
            if password.is_valid():
                return _set_password(request, subject, password)
        elif action in {"enable", "disable"}:
            return _set_enabled(request, me, subject, enabled=action == "enable")

    return render(
        request,
        "accounts/account.html",
        {
            "subject": subject,
            "me": me,
            "details": details,
            "password": password,
            "is_me": subject.pk == me.pk,
        },
    )


def _save_details(
    request: HttpRequest, me: UserProfile, subject: UserProfile, form: ProfileForm
) -> HttpResponse:
    """Change a role and a timezone, refusing to lock everybody out.

    Changing your own role is refused outright. Even with another
    administrator present it is a click away from losing this page, and an
    administrator who means to step down can be stepped down by the other one.
    """
    role = form.cleaned_data["role"]
    zone = form.cleaned_data["display_timezone"]

    if subject.pk == me.pk and role != subject.role:
        messages.error(request, "Change your own role from another administrator's account.")
        return redirect("accounts:account", pk=subject.pk)

    try:
        if role != subject.role:
            set_role(subject, role)
    except LastAdministratorError as refusal:
        messages.error(request, str(refusal))
        return redirect("accounts:account", pk=subject.pk)

    if zone != subject.display_timezone:
        subject.display_timezone = zone
        subject.save(update_fields=["display_timezone"])

    messages.success(request, f"Saved {subject.user.get_username()}.")
    return redirect("accounts:account", pk=subject.pk)


def _set_enabled(
    request: HttpRequest, me: UserProfile, subject: UserProfile, *, enabled: bool
) -> HttpResponse:
    """Let somebody sign in, or stop them."""
    if subject.pk == me.pk and not enabled:
        messages.error(request, "You cannot disable the account you are signed in with.")
        return redirect("accounts:account", pk=subject.pk)

    try:
        set_enabled(subject, enabled)
    except LastAdministratorError as refusal:
        messages.error(request, str(refusal))
        return redirect("accounts:account", pk=subject.pk)

    # Not covered by the profile signal: this writes to the Django user, and
    # losing or regaining access is exactly the kind of thing the log is for.
    AuditEvent.objects.record(
        "profile.access_changed",
        target=subject,
        detail={"username": str(subject.user), "enabled": enabled},
    )
    word = "can sign in again" if enabled else "can no longer sign in"
    messages.success(request, f"{subject.user.get_username()} {word}.")
    return redirect("accounts:account", pk=subject.pk)


def _set_password(
    request: HttpRequest, subject: UserProfile, form: NewPasswordForm
) -> HttpResponse:
    """Set somebody's password.

    The new password is never written to the log, only the fact that it
    changed. Sessions are deliberately not ended here: Django's session
    invalidation on password change applies to the person doing the changing,
    and cutting somebody off mid-view is what disabling is for.
    """
    user = subject.user
    user.set_password(form.cleaned_data["password"])
    user.save(update_fields=["password"])

    AuditEvent.objects.record(
        "profile.password_reset",
        target=subject,
        detail={"username": str(user)},
    )
    messages.success(request, f"New password set for {user.get_username()}.")
    return redirect("accounts:account", pk=subject.pk)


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
