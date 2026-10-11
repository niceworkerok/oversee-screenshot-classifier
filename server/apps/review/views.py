"""The pages a supervisor reads.

Five of them: the machines, one machine's day, one image, the live wall,
and one live frame.

The ordering inside `screenshot_image` is the only subtle thing here and it is
not negotiable. The access-log row is written *before* the bytes are sent, so
a view that fails part-way through has still recorded that somebody was shown
something. A row written afterwards goes missing exactly when it matters most
(specs/constitution.md P2).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any

from django.contrib.auth.decorators import login_required
from django.db.models import Count, F, Max, Sum
from django.http import FileResponse, Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.timesince import timesince

from apps.accounts.services import profile_of
from apps.activity.models import ActivityInterval, IntervalKind
from apps.audit.models import AccessLog, ImageVariant
from apps.captures.models import CaptureGroup, Screenshot
from apps.common.blobstore import get_blob_store
from apps.devices.models import Device, DeviceStatus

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


@login_required
def device_list(request: HttpRequest) -> HttpResponse:
    """Every machine, and enough to tell a working one from a silent one."""
    devices = (
        _visible_devices(request)
        .annotate(
            capture_count=Count("capture_groups", distinct=True),
            newest_capture=Max("capture_groups__captured_at"),
        )
        .order_by("hostname")
    )

    return render(
        request,
        "review/device_list.html",
        {"devices": devices, "now": timezone.now()},
    )


@login_required
def device_day(request: HttpRequest, device_id: str, day: str | None = None) -> HttpResponse:
    """One machine, one day, in the order it happened."""
    device = _visible_devices(request).filter(pk=device_id).first()
    if device is None:
        # 404 rather than 403, deliberately. Telling a stranger that a device
        # exists but is not theirs is already telling them something.
        raise Http404("No such device.")

    on = _parse_day(day) or timezone.localdate()
    start = timezone.make_aware(datetime.combine(on, time.min), timezone.get_current_timezone())

    groups = (
        CaptureGroup.objects.filter(
            device=device, captured_at__gte=start, captured_at__lt=start + timedelta(days=1)
        )
        .prefetch_related("screenshots__asset")
        .order_by("captured_at")
    )

    # Suppressed moments travel with the pictures rather than being filtered
    # out. A quiet hour has to read as "a rule applied" or "the agent was not
    # running", never as nothing at all (specs/constitution.md P3).
    moments: list[dict[str, Any]] = [
        {
            "group": group,
            "screenshots": list(group.screenshots.all()),
            "suppressed": group.get_suppressed_display() if group.suppressed else "",
        }
        for group in groups
    ]

    return render(
        request,
        "review/device_day.html",
        {
            "device": device,
            "day": on,
            "hours": _captures_by_hour(groups),
            "applications": _time_by_application(device, start),
            "previous_day": on - timedelta(days=1),
            "next_day": on + timedelta(days=1) if on < timezone.localdate() else None,
            "moments": moments,
            "captured": sum(len(moment["screenshots"]) for moment in moments),
            "suppressed": sum(1 for moment in moments if moment["suppressed"]),
        },
    )


@login_required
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
            # Why there is no picture, in words. "Quiet" and "never enrolled"
            # and "paused" all look identical as an empty rectangle.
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


@login_required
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


@login_required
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


def _captures_by_hour(groups: Any) -> list[dict[str, Any]]:
    """How many capture moments fell in each hour of the day.

    Twenty-four bars, always, including the empty ones. A chart that showed
    only the hours with data would make a machine that was off all morning
    look like one that worked a short day, which is the sort of wrong
    impression this product has to avoid rather than merely survive.
    """
    counts = [0] * 24
    for group in groups:
        counts[timezone.localtime(group.captured_at).hour] += 1

    tallest = max(counts) or 1
    return [
        {"hour": hour, "count": count, "height": round(count * 100 / tallest)}
        for hour, count in enumerate(counts)
    ]


def _time_by_application(device: Device, start: datetime) -> list[dict[str, Any]]:
    """Which applications the day was spent in, longest first.

    Observation, not inference: these are the intervals the agent reported,
    summed. Nothing here judges what the time was worth — categories and the
    rules behind them arrive in F4, and when they do the rule that matched
    will be shown beside the time it claimed.

    Time the agent could not attribute is kept and labelled rather than
    dropped, for the same reason a suppressed capture is a row: a total that
    quietly excluded the awkward parts would be a more flattering number and a
    less true one.
    """
    rows = (
        ActivityInterval.objects.filter(
            device=device, started_at__gte=start, started_at__lt=start + timedelta(days=1)
        )
        .values("kind", "foreground_process")
        .annotate(seconds=Sum(F("ended_at") - F("started_at")))
    )

    totals: dict[str, float] = {}
    for row in rows:
        if row["kind"] == IntervalKind.FOREGROUND:
            label = row["foreground_process"] or "unknown application"
        else:
            label = dict(IntervalKind.choices).get(row["kind"], row["kind"])

        seconds = row["seconds"]
        totals[label] = totals.get(label, 0.0) + (
            seconds.total_seconds() if isinstance(seconds, timedelta) else float(seconds or 0)
        )

    longest = max(totals.values(), default=0.0) or 1.0
    return [
        {
            "label": label,
            "minutes": round(seconds / 60),
            "width": round(seconds * 100 / longest),
        }
        for label, seconds in sorted(totals.items(), key=lambda item: -item[1])
    ]
