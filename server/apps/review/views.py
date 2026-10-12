"""The pages a supervisor works in.

The sheet of screenshots is the product: one person, one day, in time order.
The live wall and the image routes sit beside it.

The ordering inside `screenshot_image` is the only subtle thing here and it is
not negotiable. The access-log row is written *before* the bytes are sent, so
a view that fails part-way through has still recorded that somebody was shown
something. A row written afterwards goes missing exactly when it matters most
(specs/constitution.md P2).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.timesince import timesince

from apps.accounts.permissions import supervisor_only
from apps.accounts.services import profile_of
from apps.audit.models import AccessLog, AuditEvent, ImageVariant
from apps.captures.models import Screenshot
from apps.common.blobstore import get_blob_store
from apps.devices.models import AgentRunState, Device, DeviceStatus
from apps.review.contactsheet import sheet_for

# Which stored rendering each page asks for. A thumbnail is a glance while
# scrolling; the full image is a deliberate look at somebody's screen. The
# access log keeps them apart for that reason.
# How often the wall asks each tile for a newer picture. The agent sends a
# live frame every fifteen seconds, so asking faster only costs requests.
REFRESH_SECONDS = 15

VARIANT_FOR = {
    ImageVariant.THUMB: "thumb",
    ImageVariant.FULL: "original",
}


@supervisor_only
def screenshots(request: HttpRequest) -> HttpResponse:
    """One person's day, as a sheet of frames.

    The whole product, as far as a supervisor is concerned: pick a person,
    pick a day, read it. Everything is chosen with the query string rather
    than by navigating into a machine, because the question is always about a
    person on a date and never about a device identifier.

    An hour with nothing in it is left out of the detail but kept in the band
    at the top, so a day is never silently shortened to the part that has
    pictures in it.
    """
    devices = list(_visible_devices(request).order_by("hostname"))
    if not devices:
        return render(request, "review/nobody.html", {})

    chosen = _chosen_device(request, devices)
    day = _parse_day(request.GET.get("day")) or timezone.localdate()
    since = timezone.make_aware(datetime.combine(day, time.min), timezone.get_current_timezone())

    sheet = sheet_for(chosen, since=since)
    today = timezone.localdate()

    return render(
        request,
        "review/screenshots.html",
        {
            "sheet": sheet,
            # Newest hour first. The question a supervisor opens this page
            # with is "what is happening now", so the latest frame should be
            # the first thing on the page rather than the last. The band at
            # the top keeps clock order, because a clock that ran backwards
            # would be unreadable.
            "hours": [hour for hour in reversed(sheet.hours) if hour.has_anything],
            "hidden_hours": sum(1 for hour in sheet.hours if not hour.has_anything),
            "person": _name_of(chosen),
            "people": [{"device": device, "label": _name_of(device)} for device in devices],
            "previous_query": _query(chosen, day - timedelta(days=1)),
            # Empty for today, which the template renders as a dead arrow
            # rather than a link into a day that has not happened.
            "next_query": "" if day >= today else _query(chosen, day + timedelta(days=1)),
            "today_query": _query(chosen, today),
            # Caps the date picker, so nobody can navigate into a day that
            # has not happened.
            "today": today,
            # Only today can gain frames while somebody is reading it, so
            # only today polls.
            "is_today": day == today,
        },
    )


def _chosen_device(request: HttpRequest, devices: list[Device]) -> Device:
    """The machine the query string asks for, or the first one.

    An unknown or malformed id falls back rather than erroring: somebody
    editing a URL should land on a page.
    """
    asked = request.GET.get("device")
    for device in devices:
        if str(device.pk) == asked:
            return device
    return devices[0]


def _name_of(device: Device) -> str:
    """What to call this machine in front of a supervisor.

    The name the person at the keyboard gave, when they gave one. It is a
    claim and not an account, so a machine with nothing typed into it reads
    as its hostname rather than as an invented identity.
    """
    return device.registered_username or device.hostname


def _query(device: Device, day: date) -> str:
    return f"device={device.pk}&day={day.isoformat()}"


@supervisor_only
def day_counts(request: HttpRequest) -> JsonResponse:
    """How many screenshots each day of a month holds, for the calendar.

    The calendar marks the days that have something, because choosing a date
    was guesswork otherwise: an empty Tuesday and a full one looked identical
    until you landed on them.

    Counted in the organization's timezone, which is the one the rest of the
    page reads in, so a capture near midnight is on the day the page would
    put it.
    """
    device = _chosen_device(request, list(_visible_devices(request)))
    first = _parse_month(request.GET.get("month")) or timezone.localdate().replace(day=1)
    last = (first + timedelta(days=32)).replace(day=1)

    since = timezone.make_aware(datetime.combine(first, time.min), timezone.get_current_timezone())
    until = timezone.make_aware(datetime.combine(last, time.min), timezone.get_current_timezone())

    counts: dict[str, int] = {}
    rows = Screenshot.objects.filter(
        device=device, captured_at__gte=since, captured_at__lt=until
    ).values_list("captured_at", flat=True)
    for moment in rows:
        key = timezone.localtime(moment).date().isoformat()
        counts[key] = counts.get(key, 0) + 1

    return JsonResponse({"month": first.isoformat(), "days": counts})


@supervisor_only
def pulse(request: HttpRequest) -> JsonResponse:
    """How much this day holds right now, in as few bytes as possible.

    The page polls this rather than itself. A sheet of two hundred frames is
    a large document to re-fetch every thirty seconds on the chance that
    nothing has changed, and nothing changes on most polls.
    """
    device = _chosen_device(request, list(_visible_devices(request)))
    day = _parse_day(request.GET.get("day")) or timezone.localdate()
    since = timezone.make_aware(datetime.combine(day, time.min), timezone.get_current_timezone())

    captures = Screenshot.objects.filter(
        device=device, captured_at__gte=since, captured_at__lt=since + timedelta(days=1)
    ).count()

    return JsonResponse({"captures": captures})


def _parse_month(month: str | None) -> date | None:
    """The first of a month from `YYYY-MM`, or None for this one."""
    if not month:
        return None
    try:
        # Parsed by hand rather than with strptime, which ruff reads as a
        # naive-datetime trap. A month is a date, not an instant.
        year, number = (int(part) for part in month.split("-", 1))
        return date(year, number, 1)
    except (ValueError, TypeError):
        return None


def _visible_devices(request: HttpRequest) -> Any:
    """The devices this person may see.

    Scoped to their organization rather than to the whole table. With one
    organization that changes nothing today, and it is the line that stops it
    changing into a leak the first time there are two.
    """
    profile = profile_of(request.user)
    if profile is None:
        # Signed in to Django but not an Oversee user. Not an error, and not a
        # reason to show anything.
        return Device.objects.none()

    return Device.objects.filter(organization=profile.organization)


@supervisor_only
def live_wall(request: HttpRequest) -> HttpResponse:
    """Every machine's screen as it is now, not as it was.

    A tile whose frame has gone stale shows that it has gone stale. It never
    keeps displaying the last picture it had, because a frozen screen presented
    as live is how a reviewer ends up drawing conclusions about a machine that
    stopped reporting an hour ago.
    """
    devices = _visible_devices(request).select_related("live_frame").order_by("hostname")

    tiles = [
        {
            "device": device,
            "frame": frame if frame is not None and not frame.is_stale() else None,
            # Why there is no picture, in words. "Quiet", "never enrolled" and
            # "revoked" all look identical as an empty rectangle.
            "quiet": _why_quiet(device, frame),
        }
        for device in devices
        for frame in [getattr(device, "live_frame", None)]
    ]

    return render(
        request,
        "review/wall.html",
        {"tiles": tiles, "refresh_seconds": REFRESH_SECONDS},
    )


@supervisor_only
def live_frame_image(request: HttpRequest, device_id: str) -> FileResponse:
    """Serve one device's current frame, and record that it was watched.

    A stale frame is a 404 rather than a picture. There is then exactly one
    answer in the product to "is this current", and a reviewer who types the
    URL directly cannot get a stale screen with no context around it.
    """
    device = _visible_devices(request).select_related("live_frame").filter(pk=device_id).first()
    if device is None:
        raise Http404("No such device.")

    frame = getattr(device, "live_frame", None)
    if frame is None or frame.is_stale():
        raise Http404("No current picture for that machine.")

    store = get_blob_store()
    path = store.live_frame_path(device.pk)
    if not path.exists():
        raise Http404("No current picture for that machine.")

    # Before the bytes, like every other image route.
    AccessLog.objects.record_live_view(device=device, captured_at=frame.captured_at)

    return FileResponse(path.open("rb"), content_type="image/webp")


@supervisor_only
def screenshot_image(request: HttpRequest, screenshot_id: str, variant: str) -> FileResponse:
    """Serve one screenshot, and record that it was served.

    The only route to a screenshot's bytes. MEDIA_ROOT is not routed, so there
    is no second way in that skips the log.
    """
    kind = ImageVariant.THUMB if variant == "thumb" else ImageVariant.FULL

    screenshot = (
        Screenshot.objects.filter(pk=screenshot_id)
        .filter(device__in=_visible_devices(request))
        .select_related("asset", "device")
        .first()
    )
    if screenshot is None:
        raise Http404("No such screenshot.")

    store = get_blob_store()
    stored_variant = VARIANT_FOR[kind]

    # Fall back to the original when no thumbnail was derived, rather than
    # showing a broken image. Still logged as what was actually sent.
    if stored_variant == "thumb" and not screenshot.asset.has_thumbnail:
        stored_variant = "original"
        kind = ImageVariant.FULL

    if not store.exists(screenshot.asset.sha256, stored_variant):
        raise Http404("That image is no longer stored.")

    # Before the bytes. Not after, and not in a `finally`.
    AccessLog.objects.record_view(variant=kind, screenshot=screenshot)

    return FileResponse(
        store.open(screenshot.asset.sha256, stored_variant),
        content_type="image/webp",
    )


def _why_quiet(device: Device, frame: Any) -> str:
    """The sentence under a tile with no picture.

    Each of these means something different to whoever reads the wall, and an
    empty rectangle means all of them at once.
    """
    if device.status == DeviceStatus.PENDING_CONSENT:
        return "Waiting for the person at this machine to accept the monitoring notice."
    if device.status != DeviceStatus.ACTIVE:
        return f"{device.get_status_display()}. This machine is not being monitored."
    if frame is None:
        return "No preview has arrived from this machine yet."
    return (
        "Not reporting. The last preview arrived "
        f"{timesince(frame.received_at)} ago, so this is not what is on the screen now."
    )


def _parse_day(day: str | None) -> date | None:
    """A date from the URL, or None to mean today.

    A malformed date shows today rather than erroring: somebody editing a URL
    should land on a page, not a stack trace.
    """
    if not day:
        return None
    try:
        return date.fromisoformat(day)
    except ValueError:
        return None


MAX_NAME = 100


@supervisor_only
def workstations(request: HttpRequest) -> HttpResponse:
    """The machines being monitored, and what each one is called.

    The supervisor's page, not the administrator's. The name a workstation is
    shown under is the label on somebody's working day, so it belongs to the
    person who reads those days rather than to the person who manages logins.

    The agent writes that name once, on first run, and is refused if it tries
    again (`apps/devices/views.py`). This is where it can be corrected
    afterwards.
    """
    profile = profile_of(request.user)
    if profile is None:
        raise Http404("This account has no Oversee profile.")

    if request.method == "POST":
        action = request.POST.get("action", "rename")
        if action in {"stop", "resume"}:
            return _set_run_state(request, profile, stop=action == "stop")
        return _rename(request, profile)

    return render(
        request,
        "review/workstations.html",
        {
            "devices": Device.objects.filter(organization=profile.organization).order_by(
                "registered_username", "hostname"
            ),
        },
    )


def _set_run_state(request: HttpRequest, profile: Any, *, stop: bool) -> HttpResponse:
    """Pause or resume a machine's monitoring.

    Writes the wanted state and nothing else; the keeper on that machine reads
    it at its next poll and acts, within about a minute. Reversible on purpose
    — this is a pause, not a decommission, so the machine stays what it was and
    can be resumed from here.
    """
    device = _device_in(request.POST.get("device", ""), profile)
    if device is None:
        messages.error(request, "That workstation is not one of yours.")
        return redirect("review:workstations")

    wanted = AgentRunState.STOPPED if stop else AgentRunState.RUN
    if device.run_state == wanted:
        return redirect("review:workstations")

    device.run_state = wanted
    device.save(update_fields=["run_state"])
    AuditEvent.objects.record(
        "device.run_state_changed",
        target=device,
        detail={"to": wanted, "by": "supervisor"},
    )

    name = device.registered_username or device.hostname
    messages.success(
        request,
        f"{name} will stop within about a minute."
        if stop
        else f"{name} will start again within about a minute.",
    )
    return redirect("review:workstations")


def _rename(request: HttpRequest, profile: Any) -> HttpResponse:
    """Set the name a workstation's captures are shown under.

    The previous name is not kept in a second column, because the audit log
    already holds every change with who made it, and a copy would be a second
    answer that could disagree with the first.
    """
    device = _device_in(request.POST.get("device", ""), profile)
    if device is None:
        messages.error(request, "That workstation is not one of yours.")
        return redirect("review:workstations")

    asked = (request.POST.get("registered_username") or "").strip()
    if len(asked) > MAX_NAME:
        messages.error(request, f"A name can be at most {MAX_NAME} characters.")
        return redirect("review:workstations")

    was = device.registered_username
    if asked == was:
        return redirect("review:workstations")

    device.registered_username = asked
    device.save(update_fields=["registered_username"])
    AuditEvent.objects.record(
        "device.identity_changed",
        target=device,
        detail={"from": was, "to": asked, "by": "supervisor"},
    )

    messages.success(request, f"That workstation now reads as {asked or device.hostname}.")
    return redirect("review:workstations")


def _device_in(asked: str, profile: Any) -> Device | None:
    """One of this organization's devices, by id.

    Scoped in the query rather than checked afterwards, so a guessed id from
    another organization is a miss and not a disclosure. A malformed id is the
    same miss, and it has to be caught as Django's own ValidationError, which
    is not a subclass of ValueError.
    """
    if not asked:
        return None
    try:
        return Device.objects.filter(pk=asked, organization=profile.organization).first()
    except (ValidationError, ValueError, TypeError):
        return None
