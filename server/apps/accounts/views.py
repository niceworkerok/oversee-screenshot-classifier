"""The pages an administrator uses to manage who can sign in.

Accounts and nothing else. An administrator does not read screenshots and
never sees a workstation here: monitoring, and naming the machines being
monitored, belong to the supervisor and live under /review/. The two roles do
not overlap, so neither page offers a way into the other's work.
"""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render

from apps.accounts.forms import NewAccountForm, NewPasswordForm, ProfileForm
from apps.accounts.models import UserProfile
from apps.accounts.permissions import admin_only
from apps.accounts.services import (
    LastAdministratorError,
    create_account,
    is_admin,
    profile_of,
    set_enabled,
    set_role,
)
from apps.audit.models import AuditEvent


@admin_only
def people(request: HttpRequest) -> HttpResponse:
    """Everyone who can sign in to Oversee."""
    profile = profile_of(request.user)
    if profile is None:
        raise PermissionDenied("This account has no Oversee profile.")

    adding = NewAccountForm()
    if request.method == "POST":
        adding = NewAccountForm(request.POST)
        if adding.is_valid():
            return _create(request, profile, adding)

    accounts = (
        UserProfile.objects.filter(organization=profile.organization)
        .select_related("user")
        .order_by("role", "user__username")
    )

    return render(
        request,
        "accounts/people.html",
        {
            "accounts": accounts,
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

    details = _details_form(subject, me)
    password = NewPasswordForm()

    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "details":
            details = _details_form(subject, me, request.POST)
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


def _details_form(subject: UserProfile, me: UserProfile, data: Any = None) -> ProfileForm:
    """The role and timezone form, with your own role locked.

    Locked in the form rather than only refused on submit. Finding out that a
    dropdown was never going to work by using it and reading an error is a
    worse way to learn a rule than seeing it beside the control. Django's
    disabled field also ignores whatever is posted and keeps the initial
    value, so re-enabling it in the browser changes nothing.
    """
    form = ProfileForm(
        data,
        initial={"role": subject.role, "display_timezone": subject.display_timezone},
    )
    if subject.pk == me.pk:
        role = form.fields["role"]
        role.disabled = True
        role.help_text = "Your own role can only be changed from another administrator's account."
    return form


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

    # Kept as a backstop. The form's disabled field already makes this
    # impossible, but the rule matters more than the mechanism that enforces
    # it, and a later change to the form should not quietly repeal it.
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


@login_required
def home(request: HttpRequest) -> HttpResponse:
    """Where signing in lands you, which depends on what you are.

    The root used to send everybody to the screenshots. Now that the roles do
    not overlap that would answer 403 for an administrator, and a refusal on
    the first page after signing in reads as the product being broken rather
    than as a page that was never theirs.

    Somebody with no profile is sent to the screenshots to be refused there,
    because that is the honest answer: they are signed in to Django and are
    nobody in Oversee, and silently showing them a page would be worse.
    """
    if is_admin(request.user):
        return redirect("accounts:people")
    return redirect("review:screenshots")
