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
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.permissions import supervisor_only
from apps.accounts.services import profile_of
from apps.audit.models import AccessLog, AuditEvent, ImageVariant
from apps.captures.models import Screenshot
from apps.captures.services import delete_screenshots
from apps.common.blobstore import get_blob_store
from apps.devices.models import (
    MAX_CAPTURE_INTERVAL_SECONDS,
    MIN_CAPTURE_INTERVAL_SECONDS,
    AgentRunState,
    Device,
)
from apps.review.clock import clock_note, read_in_device_time
from apps.review.contactsheet import PAGE_SIZE, sheet_for

# Which stored rendering each page asks for. A thumbnail is a glance while
# scrolling; the full image is a deliberate look at somebody's screen. The
# access log keeps them apart for that reason.
VARIANT_FOR = {
    ImageVariant.THUMB: "thumb",
    ImageVariant.FULL: "original",
}


@supervisor_only
def screenshots(request: HttpRequest) -> HttpResponse:
    """One person, the last 24 hours, as a sheet of frames.

    The whole product, as far as a supervisor is concerned. The page opens on
    a rolling window that ends now, because the question it is opened with is
    "what has this person been doing", and a calendar day answers that badly:
    first thing in the morning the day is nearly empty, and at midnight it
    resets and hides the evening that just happened. The window is always the
    24 hours up to the current hour instead.

    The calendar is still there for looking further back. Picking an older day
    shows that whole day, midnight to midnight, which is the right shape for
    history that is no longer moving. Picking today returns to the live window.

    An hour with nothing in it is left out of the detail but kept in the band
    at the top, so the window is never silently shortened to the part that has
    pictures in it.
    """
    devices = list(_visible_devices(request).order_by("hostname"))
    if not devices:
        return render(request, "review/nobody.html", {})

    chosen = _chosen_device(request, devices)
    # Before the first read of "today". Everything below — the window, the
    # hour rows, the labels, the calendar — is derived from the active zone,
    # and this page is about one machine, so that zone is the machine's own.
    zone = read_in_device_time(chosen)
    today = timezone.localdate()
    day = _parse_day(request.GET.get("day"))

    # No day asked for, or today asked for, both mean the live window. Today as
    # a fixed calendar day is the shape this page exists to avoid, so it is
    # never shown: asking for it lands on the rolling view instead. The
    # condition is repeated here rather than read from `live` so the type
    # checker can see that `day` is a real date in the branch that uses it.
    if day is None or day >= today:
        live = True
        since = _live_since()
        view_day: date | None = None
        day_value = ""
        focus_date = today
        previous_query = _query(chosen, today - timedelta(days=1))
        # Nothing comes after the window that ends now.
        next_query = ""
    else:
        live = False
        since = _day_start(day)
        view_day = day
        day_value = day.isoformat()
        focus_date = day
        previous_query = _query(chosen, day - timedelta(days=1))
        # Stepping forward out of yesterday lands on the live window rather
        # than on today-as-a-calendar-day, which this page does not show.
        next_query = (
            _live_query(chosen)
            if day + timedelta(days=1) >= today
            else _query(chosen, day + timedelta(days=1))
        )

    page = _parse_page(request.GET.get("page"))
    sheet = sheet_for(chosen, since=since, offset=(page - 1) * PAGE_SIZE)

    # Older/newer pages of the detail strip, keeping the person and day. Page 1
    # carries no page parameter, so its URL stays clean.
    base = _query(chosen, view_day) if view_day else _live_query(chosen)
    newer_query = ""
    if sheet.has_prev:
        newer_page = sheet.page - 1
        newer_query = base if newer_page <= 1 else f"{base}&page={newer_page}"
    older_query = f"{base}&page={sheet.page + 1}" if sheet.has_next else ""

    # The band's axis reads as time-since-now while live — the window ends now,
    # so "6h ago … now" is the honest, monotonic way to label it, where clock
    # times that wrap past midnight read as nonsense. A fixed past day keeps
    # clock times, because that is what that day actually was.
    clock_ticks = (
        ["24h ago", "18h ago", "12h ago", "6h ago", "now"]
        if live
        else _clock_ticks(sheet, since)
    )

    return render(
        request,
        "review/screenshots.html",
        {
            "sheet": sheet,
            "live": live,
            # The date of the window being read, or None while live. The
            # template shows "Last 24 hours" rather than a date when it is None.
            "view_day": view_day,
            # Newest hour first. The question a supervisor opens this page
            # with is "what is happening now", so the latest frame should be
            # the first thing on the page rather than the last. The band at
            # the top keeps clock order, because a clock that ran backwards
            # would be unreadable.
            # Only hours with thumbnails on this page; the band above still
            # covers the whole window.
            "hours": [hour for hour in reversed(sheet.hours) if hour.frames],
            "older_query": older_query,
            "newer_query": newer_query,
            # Five labels under the band, spaced across the window: relative
            # while live, clock times for a fixed past day.
            "clock_ticks": clock_ticks,
            "person": _name_of(chosen),
            "people": [{"device": device, "label": _name_of(device)} for device in devices],
            "previous_query": previous_query,
            "next_query": next_query,
            "today_query": _live_query(chosen),
            # The day the calendar highlights, empty while live so nothing is
            # marked chosen. Also the day the person-picker carries, so
            # switching person stays in whichever view you were in.
            "day_value": day_value,
            # A real date for the calendar to open on, even while live.
            "focus_date": focus_date,
            # Caps the date picker, so nobody can navigate into a day that
            # has not happened.
            "today": today,
            # Which clock every time on this page is in. Shown, because a
            # supervisor abroad would otherwise have no way to tell whether
            # 09:14 is the worker's morning or their own.
            "clock_note": clock_note(zone),
        },
    )


def _live_since() -> datetime:
    """The start of the rolling 24-hour window: 23 hours before this one.

    Aligned to the top of the hour so the band's columns and its labels fall
    on round times rather than on whatever minute it happens to be.
    """
    now = timezone.localtime()
    floor = now.replace(minute=0, second=0, microsecond=0)
    return floor - timedelta(hours=23)


def _day_start(day: date) -> datetime:
    """Midnight of a calendar day, on the workstation's own clock.

    One spelling, because the screenshots sheet, the pulse count and the day
    delete must all bound a day the same way — a divergence would delete or
    count a different set of frames than the day the supervisor is looking at.
    """
    return timezone.make_aware(datetime.combine(day, time.min), timezone.get_current_timezone())


def _clock_ticks(sheet: Any, since: datetime) -> list[str]:
    """Five evenly spaced hour labels across the band."""
    end = timezone.localtime(since + timedelta(hours=24)).strftime("%H:%M")
    # A calendar day ends at the next midnight, which reads better as 24:00
    # than as a second 00:00 at the far end of the same band.
    if end == "00:00":
        end = "24:00"
    return [sheet.hours[index].label for index in (0, 6, 12, 18)] + [end]


def _live_query(device: Device) -> str:
    """The query string for the live window: a person and no day."""
    return f"device={device.pk}"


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

    A supervisor's own label if they set one; otherwise the IP address the
    machine last connected from, which is how a developer's PC is recognised
    now that the agent asks for no name (FR-A4); and the hostname only if the
    machine has never connected.
    """
    return device.registered_username or device.last_seen_ip or device.hostname


def _query(device: Device, day: date) -> str:
    return f"device={device.pk}&day={day.isoformat()}"


@supervisor_only
def day_counts(request: HttpRequest) -> JsonResponse:
    """How many screenshots each day of a month holds, for the calendar.

    The calendar marks the days that have something, because choosing a date
    was guesswork otherwise: an empty Tuesday and a full one looked identical
    until you landed on them.

    Counted on the workstation's own clock, the same one the rest of the page
    reads in, so a capture near midnight falls on the day the page would put
    it rather than on the day the supervisor's own clock would.
    """
    device = _chosen_device(request, list(_visible_devices(request)))
    read_in_device_time(device)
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
    read_in_device_time(device)
    today = timezone.localdate()
    day = _parse_day(request.GET.get("day"))
    # Must match the view's own windowing, or the count the page compares
    # against would be measured over a different stretch of time than the
    # frames it is deciding whether to refresh.
    since = _live_since() if (day is None or day >= today) else _day_start(day)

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


# A supervisor-set retention has to name some age; a day is the smallest so
# "older than 0" can never mean "everything", and ten years is past any real
# policy, so a typo lands inside sane bounds rather than deleting a surprise.
MAX_RETENTION_DAYS = 3650


def _purge(device: Device, captures: Any, *, action: str, detail: dict[str, Any]) -> int:
    """Audit then hard-delete a set of captures for one device; return the count.

    The audit row is written before the pictures are removed, so the fact that
    a supervisor deleted them outlives them (constitution P2). Shared by all
    three delete paths, so the record is made the same way every time.
    """
    count = captures.count()
    if count:
        AuditEvent.objects.record(
            action, target=device, detail={**detail, "count": count, "by": "supervisor"}
        )
        delete_screenshots(captures)
    return count


def _plural(count: int) -> str:
    return "" if count == 1 else "s"


@supervisor_only
@require_POST
def delete_captures(request: HttpRequest) -> HttpResponse:
    """Delete one or several chosen screenshots (FR-R8).

    The viewer's single Delete and the strip's multi-select both post here, so
    one id or many is the same path. Scoped to one of this supervisor's own
    devices; ids outside it are simply not matched, never a disclosure.
    """
    profile = profile_of(request.user)
    device = _device_in(request.POST.get("device", ""), profile) if profile else None
    if device is None:
        raise Http404("No such person.")

    captures = Screenshot.objects.filter(
        pk__in=request.POST.getlist("screenshot"), device=device
    )
    count = _purge(device, captures, action="capture.deleted", detail={})
    if count:
        messages.success(request, f"Deleted {count} screenshot{_plural(count)}.")
    else:
        messages.info(request, "Nothing selected to delete.")
    return _back_to_sheet(device, _parse_day(request.POST.get("day")))


@supervisor_only
@require_POST
def delete_day(request: HttpRequest) -> HttpResponse:
    """Delete every screenshot for one person on one calendar day (FR-R8)."""
    profile = profile_of(request.user)
    device = _device_in(request.POST.get("device", ""), profile) if profile else None
    day = _parse_day(request.POST.get("day"))
    if device is None or day is None:
        raise Http404("No such day for this person.")

    # On the machine's clock, like the page the button was pressed on. On any
    # other clock this would delete a different set of screenshots than the
    # day the supervisor was looking at, which is not a mistake that can be
    # undone.
    read_in_device_time(device)
    since = _day_start(day)
    captures = Screenshot.objects.filter(
        device=device, captured_at__gte=since, captured_at__lt=since + timedelta(days=1)
    )
    count = _purge(device, captures, action="capture.day_deleted", detail={"day": day.isoformat()})
    if count:
        messages.success(
            request, f"Deleted {count} screenshot{_plural(count)} from {day.isoformat()}."
        )
    else:
        messages.info(request, f"Nothing to delete on {day.isoformat()}.")
    return _back_to_sheet(device, day)


@supervisor_only
@require_POST
def delete_older(request: HttpRequest) -> HttpResponse:
    """Delete every screenshot for one person older than N days (FR-R8).

    The supervisor's own retention: older than thirty days, a week, or whatever
    number they type. Guarded to at least one day, so this cannot be turned
    into "delete everything" by typing a zero.
    """
    profile = profile_of(request.user)
    device = _device_in(request.POST.get("device", ""), profile) if profile else None
    if device is None:
        raise Http404("No such person.")

    try:
        days = int(request.POST.get("days", ""))
    except (TypeError, ValueError):
        messages.error(request, "Enter a whole number of days.")
        return _back_to_sheet(device, _parse_day(request.POST.get("day")))
    if not 1 <= days <= MAX_RETENTION_DAYS:
        messages.error(request, f"Days must be between 1 and {MAX_RETENTION_DAYS}.")
        return _back_to_sheet(device, _parse_day(request.POST.get("day")))

    cutoff = timezone.now() - timedelta(days=days)
    captures = Screenshot.objects.filter(device=device, captured_at__lt=cutoff)
    count = _purge(
        device, captures, action="capture.purged_older", detail={"older_than_days": days}
    )
    if count:
        messages.success(
            request, f"Deleted {count} screenshot{_plural(count)} older than {days} days."
        )
    else:
        messages.info(request, f"No screenshots older than {days} days.")
    return _back_to_sheet(device, _parse_day(request.POST.get("day")))


def _back_to_sheet(device: Device, day: date | None) -> HttpResponse:
    """Redirect to the sheet we acted on, keeping the person and the day.

    Built from the same query helpers the template's links use, so the way a
    sheet is addressed lives in one place.
    """
    query = _query(device, day) if day else _live_query(device)
    return redirect(f"{reverse('review:screenshots')}?{query}")


def _parse_page(value: str | None) -> int:
    """A 1-based page number from the URL, clamped to at least 1.

    A malformed page falls back to the first, so editing a URL lands on a page
    rather than a stack trace.
    """
    try:
        return max(1, int(value or 1))
    except (TypeError, ValueError):
        return 1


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
def users(request: HttpRequest) -> HttpResponse:
    """The developers being monitored, and what each one is called.

    The supervisor's page, not the administrator's. The name shown is the label
    on somebody's working day, so it belongs to the person who reads those days
    rather than to the person who manages logins.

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
        if action == "interval":
            return _set_interval(request, profile)
        return _rename(request, profile)

    return render(
        request,
        "review/users.html",
        {
            "devices": Device.objects.filter(organization=profile.organization).order_by(
                "registered_username", "hostname"
            ),
        },
    )


def _set_interval(request: HttpRequest, profile: Any) -> HttpResponse:
    """Set how often one developer's screen is captured.

    Per developer, not per organization. The value is written on the device and
    the agent picks it up at its next policy poll, within about a minute.
    """
    device = _device_in(request.POST.get("device", ""), profile)
    if device is None:
        messages.error(request, "That user is not one of yours.")
        return redirect("review:users")

    try:
        seconds = int(request.POST.get("capture_interval_seconds", ""))
    except (TypeError, ValueError):
        messages.error(request, "Enter a whole number of seconds.")
        return redirect("review:users")

    if not MIN_CAPTURE_INTERVAL_SECONDS <= seconds <= MAX_CAPTURE_INTERVAL_SECONDS:
        messages.error(
            request,
            f"The interval must be between {MIN_CAPTURE_INTERVAL_SECONDS} seconds "
            f"and {MAX_CAPTURE_INTERVAL_SECONDS // 60} minutes.",
        )
        return redirect("review:users")

    if seconds != device.capture_interval_seconds:
        was = device.capture_interval_seconds
        device.capture_interval_seconds = seconds
        device.save(update_fields=["capture_interval_seconds"])
        AuditEvent.objects.record(
            "device.capture_interval_changed",
            target=device,
            detail={"from": was, "to": seconds, "by": "supervisor"},
        )
        name = device.registered_username or device.hostname
        messages.success(
            request, f"{name} is now captured every {seconds} seconds (within about a minute)."
        )
    return redirect("review:users")


def _set_run_state(request: HttpRequest, profile: Any, *, stop: bool) -> HttpResponse:
    """Pause or resume a machine's monitoring.

    Writes the wanted state and nothing else; the keeper on that machine reads
    it at its next poll and acts, within about a minute. Reversible on purpose
    — this is a pause, not a decommission, so the machine stays what it was and
    can be resumed from here.
    """
    device = _device_in(request.POST.get("device", ""), profile)
    if device is None:
        messages.error(request, "That user is not one of yours.")
        return redirect("review:users")

    wanted = AgentRunState.STOPPED if stop else AgentRunState.RUN
    if device.run_state == wanted:
        return redirect("review:users")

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
    return redirect("review:users")


def _rename(request: HttpRequest, profile: Any) -> HttpResponse:
    """Set the name a workstation's captures are shown under.

    The previous name is not kept in a second column, because the audit log
    already holds every change with who made it, and a copy would be a second
    answer that could disagree with the first.
    """
    device = _device_in(request.POST.get("device", ""), profile)
    if device is None:
        messages.error(request, "That user is not one of yours.")
        return redirect("review:users")

    asked = (request.POST.get("registered_username") or "").strip()
    if len(asked) > MAX_NAME:
        messages.error(request, f"A name can be at most {MAX_NAME} characters.")
        return redirect("review:users")

    was = device.registered_username
    if asked == was:
        return redirect("review:users")

    device.registered_username = asked
    device.save(update_fields=["registered_username"])
    AuditEvent.objects.record(
        "device.identity_changed",
        target=device,
        detail={"from": was, "to": asked, "by": "supervisor"},
    )

    messages.success(request, f"Name changed to {asked or device.hostname}.")
    return redirect("review:users")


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
