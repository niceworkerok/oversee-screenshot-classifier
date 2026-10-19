"""Which clock a review page reads in.

The pages that show one workstation read in that workstation's own timezone,
not the supervisor's and not the server's. A screenshot taken at 09:14 on
somebody's PC says 09:14 to every supervisor who opens it, wherever they are
sitting, because the time a reviewer talks about is the time that was in front
of the person being reviewed.

The zone comes from the device, which the agent reports at enrolment as an IANA
name such as `Asia/Tashkent` (`client/Oversee.Core/Time/LocalTimezone.cs`).
Switching the whole request to it is what makes the day boundaries, the hour
rows, the band, the calendar counts and the day delete agree with each other:
each of those is derived from the active zone, and a page that mixed two zones
would count a capture into one day and draw it in another.

The capture groups also store the zone each capture was actually taken in,
which differs on a laptop that travels. That is deliberately not used to place
frames on this page: an hour grid built from per-capture zones would overlap
itself the day somebody flew, and an unreadable timeline is a worse answer than
a slightly stale one. `CaptureGroup.local_captured_at` is still there for
anybody who needs the exact local stamp of a single capture.

Pages not tied to a single machine — signing in, the people and workstations
lists — keep the site-wide zone that `DisplayTimezoneMiddleware` activates.
"""

from __future__ import annotations

import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import structlog
from django.utils import timezone

from apps.devices.models import Device

logger = structlog.get_logger("oversee.review")


def zone_of(device: Device) -> datetime.tzinfo:
    """The workstation's own zone, or the site-wide one if it cannot be read.

    A device enrolled before the agent learned to convert Windows zone names,
    or one whose zone has since been dropped from the database on this server,
    must not take a review page down. Falling back to the zone the rest of the
    site uses leaves the page readable, and the warning says which machine to
    look at.
    """
    name = (device.device_timezone or "").strip()
    if not name:
        return timezone.get_current_timezone()

    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning("device_timezone_unknown", device=str(device.pk), name=name)
        return timezone.get_current_timezone()


def read_in_device_time(device: Device) -> datetime.tzinfo:
    """Switch the rest of this request to the workstation's clock.

    Called early in every view that is about one machine, before anything reads
    the current date or builds a window. The middleware deactivates the zone
    when the response is finished, so nothing leaks into the next request.
    """
    zone = zone_of(device)
    timezone.activate(zone)
    return zone


def clock_note(zone: datetime.tzinfo) -> str:
    """How the page tells a supervisor which clock they are reading.

    The offset is spelled out beside the name because the name alone means
    nothing to somebody in another country, and the whole point of this is that
    two people in two countries read the same page the same way.
    """
    now = datetime.datetime.now(zone)
    offset = now.utcoffset() or datetime.timedelta(0)

    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    hours, minutes = divmod(abs(total_minutes), 60)

    name = getattr(zone, "key", None) or now.tzname() or "local time"
    return f"{name} (UTC{sign}{hours:02d}:{minutes:02d})"
