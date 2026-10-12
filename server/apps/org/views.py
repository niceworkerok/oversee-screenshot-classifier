"""How often the agent takes a picture.

The one page both roles can open. A capture policy version is immutable once
an agent is using it — a screenshot has to stay explainable by the rules that
actually applied when it was taken — so changing the interval does not edit
anything. It copies the active version, changes the one number, and makes the
copy active. The old version stays exactly as it was.

Nothing here reaches a workstation directly. Each agent asks for its policy on
its own schedule and moves to whatever is active then, so a change made here
takes up to one poll interval to arrive. The page says so rather than
pretending the fleet turns on a sixpence.
"""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.validators import MaxValueValidator, MinValueValidator
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render

from apps.accounts.models import UserProfile
from apps.accounts.permissions import admin_or_supervisor
from apps.accounts.services import profile_of
from apps.org.models import DEFAULT_POLICY_POLL_INTERVAL_SECONDS, CapturePolicy
from apps.org.services import NoActivePolicyError, active_policy_for, clone_to_new_version

# The same bounds the model enforces. Repeated here so the form refuses a bad
# value with a message beside the field rather than letting full_clean raise
# after the work of cloning has begun.
MIN_INTERVAL = 30
MAX_INTERVAL = 3600


class CaptureForm(forms.Form):
    capture_interval_seconds = forms.IntegerField(
        label="Change to",
        min_value=MIN_INTERVAL,
        max_value=MAX_INTERVAL,
        validators=[MinValueValidator(MIN_INTERVAL), MaxValueValidator(MAX_INTERVAL)],
        help_text=f"Between {MIN_INTERVAL} seconds and {MAX_INTERVAL // 60} minutes.",
        widget=forms.NumberInput(attrs={"step": 10, "inputmode": "numeric"}),
    )


@admin_or_supervisor
def capture(request: HttpRequest) -> HttpResponse:
    """Read the interval, and change it by publishing a new policy version."""
    profile = profile_of(request.user)
    if profile is None:
        raise PermissionDenied("This account has no Oversee profile.")

    try:
        policy = active_policy_for(profile.organization)
    except NoActivePolicyError as missing:
        # Not an error page. An organization with no active policy is a real
        # state the setup command can leave behind, and saying so is more use
        # than a stack trace.
        return render(request, "org/capture.html", {"nothing": str(missing)})

    form = CaptureForm(initial={"capture_interval_seconds": policy.capture_interval_seconds})
    if request.method == "POST":
        form = CaptureForm(request.POST)
        if form.is_valid():
            return _publish(request, profile, policy, form)

    return render(
        request,
        "org/capture.html",
        {
            "policy": policy,
            "form": form,
            "poll_minutes": max(1, round(policy.policy_poll_interval_seconds / 60)),
        },
    )


def _publish(
    request: HttpRequest, profile: UserProfile, policy: CapturePolicy, form: CaptureForm
) -> HttpResponse:
    """Publish the new interval as the next policy version.

    A no-op change returns quietly rather than minting a version that differs
    from the last one in nothing. Policy versions are the record of what the
    rules were; filling it with identical entries makes it harder to read.
    """
    asked = form.cleaned_data["capture_interval_seconds"]
    if asked == policy.capture_interval_seconds:
        return redirect("org:capture")

    # Bring the poll cadence down to the current default at the same time, so a
    # fleet still on the old five-minute poll converges to a fast one the first
    # time anyone touches capture settings. Only ever lowered, never raised —
    # the point is that a change made here is felt soon, and the agent cannot
    # feel it until its next poll.
    poll = min(policy.policy_poll_interval_seconds, DEFAULT_POLICY_POLL_INTERVAL_SECONDS)

    made = clone_to_new_version(
        policy,
        created_by=profile,
        activate=True,
        capture_interval_seconds=asked,
        policy_poll_interval_seconds=poll,
    )
    minutes = max(1, round(poll / 60))
    messages.success(
        request,
        f"Capturing every {asked} seconds from policy version {made.version}. "
        f"Each agent applies it at its next check, within about {minutes} "
        f"minute{'s' if minutes != 1 else ''}.",
    )
    return redirect("org:capture")
