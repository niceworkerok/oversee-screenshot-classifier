"""Accepting a screenshot.

The order of operations here is deliberate and worth reading before changing.

The digest is verified before anything else looks at the bytes, so a truncated
or tampered upload is refused rather than decoded. The image is then validated
and re-encoded by us rather than trusted, because what arrives is an untrusted
file from a workstation and the thumbnail a reviewer sees should be something
this server produced. The bytes are written to disk *before* the database row
that points at them: a file nothing references is recoverable waste, while a
row pointing at a missing file is a broken image a reviewer meets weeks later
(specs/spec.md NFR-6).

Everything is keyed on an identifier the agent chose, so sending the same
capture twice converges on one row instead of creating a second (FR-U6).
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import structlog
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from apps.audit.models import AuditEvent
from apps.captures.models import (
    MAX_CLOCK_SKEW_AHEAD,
    CaptureGap,
    CaptureGroup,
    ImageAsset,
    LiveFrame,
    Screenshot,
)
from apps.common.blobstore import get_blob_store
from apps.devices.models import Device

logger = structlog.get_logger("oversee.captures")

# Formats an agent may send. WebP is what it should send; PNG and JPEG are
# accepted so a fallback encoder does not block a capture entirely.
ACCEPTED_FORMATS = frozenset({"WEBP", "PNG", "JPEG"})

# A screenshot larger than this in either direction is not a screenshot. The
# policy caps the long edge far below this; the ceiling exists so a crafted
# header cannot ask us to allocate an enormous buffer.
MAX_DIMENSION = 16_384

# Pillow's own guard against decompression bombs, set explicitly rather than
# left to the default so the limit is a decision rather than an accident.
Image.MAX_IMAGE_PIXELS = 50_000_000

THUMBNAIL_LONG_EDGE = 320
THUMBNAIL_QUALITY = 70

# A live preview frame is a different thing from a retained capture, so it has
# its own ceilings. The agent is asked for 960px at quality 45, which costs
# about 40 KB; these limits leave room for a worse encoder without letting a
# full-size screenshot in through the preview door. A frame that arrives
# oversized is a misconfigured agent, and accepting it would quietly turn the
# cheap stream into the expensive one.
MAX_LIVE_FRAME_BYTES = 400 * 1024
LIVE_FRAME_MAX_DIMENSION = 2_000


class CaptureRejectedError(Exception):
    """Base class for an upload the server will not store."""


class DigestMismatchError(CaptureRejectedError):
    """The bytes received do not match the digest the agent declared.

    Could be a truncated upload or a corrupted one. Either way the agent should
    send it again, which is why this is distinct from a malformed request.
    """


class ImageTooLargeError(CaptureRejectedError):
    """Larger than the policy allows."""


class UnsupportedImageError(CaptureRejectedError):
    """Not a decodable image in an accepted format."""


class TimestampFromTheFutureError(CaptureRejectedError):
    """Claimed to have been taken further ahead than any clock drift explains.

    Accepting it would place a capture in a part of the timeline that has not
    happened, which makes the whole day unreadable.
    """


class GroupBelongsToAnotherDeviceError(CaptureRejectedError):
    """The capture identifier is already in use by a different device.

    The agent chooses this identifier, so this is the one place a device could
    try to attach a capture to somebody else's history.
    """


@dataclass(frozen=True)
class ImageFacts:
    width: int
    height: int
    image_format: str
    byte_size: int


def _record_group_hijack_attempt(device: Device, existing: CaptureGroup) -> None:
    """Record a device claiming a capture identifier that is not its own.

    Recorded here, where it is detected, rather than in the view: it is worth
    knowing about however the upload arrived, and a run of these is what an
    agent probing for other devices' data would look like.
    """
    AuditEvent.objects.record(
        "security.capture_group_hijack_attempt",
        target=device,
        detail={
            "claiming_device": str(device.pk),
            "group_id": str(existing.pk),
            "group_owner": str(existing.device_id),
        },
    )
    logger.warning(
        "capture_group_hijack_attempt",
        claiming_device_id=str(device.pk),
        group_owner_id=str(existing.device_id),
    )


def verify_digest(data: bytes, declared_sha256: str) -> str:
    """Confirm the bytes are the ones the agent said it was sending."""
    actual = hashlib.sha256(data).hexdigest()
    if actual != declared_sha256.lower():
        raise DigestMismatchError(
            "The uploaded bytes do not match the declared digest. Send the capture again."
        )
    return actual


def inspect_image(data: bytes, *, max_bytes: int, max_dimension: int = MAX_DIMENSION) -> ImageFacts:
    """Decode far enough to be sure this is an image we can serve.

    Size is checked before decoding, because the cheapest way to refuse an
    enormous upload is to not parse it.
    """
    if len(data) > max_bytes:
        raise ImageTooLargeError(f"The image is {len(data)} bytes; the limit here is {max_bytes}.")

    try:
        with Image.open(io.BytesIO(data)) as probe:
            # verify() checks structure without decoding pixel data, and
            # leaves the object unusable afterwards — hence the second open.
            probe.verify()
            image_format = (probe.format or "").upper()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise UnsupportedImageError("That file could not be read as an image.") from exc

    if image_format not in ACCEPTED_FORMATS:
        raise UnsupportedImageError(
            f"{image_format or 'unknown'} is not an accepted format; "
            f"expected one of {sorted(ACCEPTED_FORMATS)}."
        )

    try:
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
    except (UnidentifiedImageError, OSError) as exc:
        raise UnsupportedImageError("That file could not be read as an image.") from exc

    if width > max_dimension or height > max_dimension or width < 1 or height < 1:
        raise UnsupportedImageError(f"{width}x{height} is not a plausible screen size.")

    return ImageFacts(width=width, height=height, image_format=image_format, byte_size=len(data))


def derive_thumbnail(data: bytes) -> bytes:
    """A small WebP rendering, produced here rather than trusted.

    The agent could send its own thumbnail, but then a reviewer scrolling a day
    would be looking at images this server never inspected. Re-encoding also
    strips whatever metadata the original carried.
    """
    with Image.open(io.BytesIO(data)) as image:
        thumbnail = image.convert("RGB")
        thumbnail.thumbnail((THUMBNAIL_LONG_EDGE, THUMBNAIL_LONG_EDGE))
        buffer = io.BytesIO()
        thumbnail.save(buffer, format="WEBP", quality=THUMBNAIL_QUALITY)
        return buffer.getvalue()


def check_timestamp(captured_at: datetime) -> datetime:
    if captured_at > timezone.now() + MAX_CLOCK_SKEW_AHEAD:
        raise TimestampFromTheFutureError(
            "That capture is dated too far in the future. Check the workstation clock."
        )
    return captured_at


def store_capture(
    device: Device,
    *,
    group_id: Any,
    captured_at: datetime,
    reason: str,
    display_index: int,
    image_data: bytes,
    declared_sha256: str,
    device_timezone: str = "UTC",
    foreground_process: str = "",
    foreground_title: str = "",
    display_count: int = 1,
    is_foreground_display: bool = True,
) -> tuple[Screenshot, bool]:
    """Store one screenshot. Returns the row and whether it was newly created.

    Safe to call twice with the same group identifier and display: the second
    call returns the first result and writes nothing, which is what lets an
    agent retry an upload whose response it never saw.
    """
    check_timestamp(captured_at)
    digest = verify_digest(image_data, declared_sha256)
    facts = inspect_image(image_data, max_bytes=device.policy.max_image_bytes)

    group = _resolve_group(
        device,
        group_id=group_id,
        captured_at=captured_at,
        reason=reason,
        device_timezone=device_timezone,
        foreground_process=foreground_process,
        foreground_title=foreground_title,
        display_count=display_count,
    )

    existing = Screenshot.objects.filter(group=group, display_index=display_index).first()
    if existing is not None:
        logger.info(
            "capture_already_stored",
            device_id=str(device.pk),
            group_id=str(group.pk),
            display_index=display_index,
        )
        return existing, False

    store = get_blob_store()
    # Bytes first. A file nothing points at is recoverable waste; a row
    # pointing at a missing file is a broken image for a reviewer.
    store.store_bytes(image_data, digest, "original")
    store.store_bytes(derive_thumbnail(image_data), digest, "thumb")

    with transaction.atomic():
        asset, _ = ImageAsset.objects.get_or_create(
            sha256=digest,
            defaults={
                "byte_size": facts.byte_size,
                "width": facts.width,
                "height": facts.height,
                "image_format": facts.image_format.lower(),
                "has_thumbnail": True,
            },
        )
        # F() rather than a read-modify-write, so two uploads of the same
        # image at the same moment cannot lose a reference.
        ImageAsset.objects.filter(pk=asset.pk).update(reference_count=F("reference_count") + 1)

        screenshot = Screenshot.objects.create(
            group=group,
            device=device,
            captured_at=captured_at,
            display_index=display_index,
            is_foreground_display=is_foreground_display,
            asset=asset,
        )

        Device.objects.filter(pk=device.pk).update(last_capture_at=timezone.now())

    logger.info(
        "capture_stored",
        device_id=str(device.pk),
        group_id=str(group.pk),
        display_index=display_index,
        byte_size=facts.byte_size,
        sha256=digest,
    )
    return screenshot, True


def record_suppressed_capture(
    device: Device,
    *,
    group_id: Any,
    captured_at: datetime,
    reason: str,
    suppressed: str,
    device_timezone: str = "UTC",
    foreground_process: str = "",
    display_count: int = 1,
) -> tuple[CaptureGroup, bool]:
    """Record a moment that was deliberately not captured.

    A blocked application, a locked session or a pause produces a row with no
    image. Without it the timeline would show a hole, and a reviewer cannot
    tell a hole caused by a privacy rule from one caused by a broken agent
    (specs/constitution.md P3).

    The window title is deliberately not stored for a blocklist suppression:
    the point of the rule is that this window's contents are private, and the
    title is often the most revealing part.
    """
    check_timestamp(captured_at)

    existing = CaptureGroup.objects.filter(pk=group_id).first()
    if existing is not None:
        if existing.device_id != device.pk:
            _record_group_hijack_attempt(device, existing)
            raise GroupBelongsToAnotherDeviceError(
                "That capture identifier belongs to another device."
            )
        return existing, False

    group = CaptureGroup.objects.create(
        id=group_id,
        device=device,
        captured_at=captured_at,
        device_timezone=device_timezone,
        reason=reason,
        suppressed=suppressed,
        foreground_process=foreground_process,
        display_count=display_count,
    )
    logger.info(
        "capture_suppressed",
        device_id=str(device.pk),
        group_id=str(group.pk),
        suppressed=suppressed,
    )
    return group, True


def _resolve_group(
    device: Device,
    *,
    group_id: Any,
    captured_at: datetime,
    reason: str,
    device_timezone: str,
    foreground_process: str,
    foreground_title: str,
    display_count: int,
) -> CaptureGroup:
    """Find or create the moment this screenshot belongs to.

    A multi-monitor capture arrives as several requests sharing one identifier,
    so the first creates the group and the rest attach to it.
    """
    existing = CaptureGroup.objects.filter(pk=group_id).first()
    if existing is not None:
        if existing.device_id != device.pk:
            # The agent chooses this identifier, so this is the one place a
            # device could try to attach a capture to somebody else's history.
            _record_group_hijack_attempt(device, existing)
            raise GroupBelongsToAnotherDeviceError(
                "That capture identifier belongs to another device."
            )
        return existing

    return CaptureGroup.objects.create(
        id=group_id,
        device=device,
        captured_at=captured_at,
        device_timezone=device_timezone,
        reason=reason,
        foreground_process=foreground_process,
        foreground_title=foreground_title,
        display_count=display_count,
    )


def store_live_frame(
    device: Device,
    *,
    image_data: bytes,
    declared_sha256: str,
    captured_at: datetime,
) -> LiveFrame:
    """Replace a device's preview frame.

    Deliberately unlike `store_capture` in three ways, and each difference is
    the point of this stream rather than a simplification of it.

    No `ImageAsset` row and no content-addressed file. The frame lives at a
    path named after the device, so writing a new one overwrites the old one
    and there is nothing to deduplicate, reference-count or expire. One file
    per device, forever, no matter how long the agent runs.

    No `CaptureGroup` and no `Screenshot`. Nothing that reads the timeline can
    reach a live frame, so a preview can never be presented as a record of
    what happened (specs/plan.md §3.3).

    No thumbnail. The frame is already small enough to be the thumbnail.

    `last_capture_at` is left alone, because a preview frame is not a capture.
    A device sending previews while its captures fail is a fault a supervisor
    has to be able to see.
    """
    check_timestamp(captured_at)
    # The digest is checked and then discarded. It is here to prove the bytes
    # arrived intact, not to name them: a live frame is addressed by device.
    verify_digest(image_data, declared_sha256)
    facts = inspect_image(
        image_data,
        max_bytes=MAX_LIVE_FRAME_BYTES,
        max_dimension=LIVE_FRAME_MAX_DIMENSION,
    )

    store = get_blob_store()
    # Replacing the file *is* deleting the previous one: same path, atomic
    # rename. Nothing else may point at it, which is why the live frame is kept
    # out of the content-addressed tree — a digest shared with a retained
    # capture would make this overwrite destroy evidence.
    store.store_live_frame(image_data, device.pk)

    frame, _ = LiveFrame.objects.update_or_create(
        device=device,
        defaults={
            "captured_at": captured_at,
            "received_at": timezone.now(),
            "byte_size": facts.byte_size,
            "width": facts.width,
            "height": facts.height,
        },
    )

    logger.info(
        "live_frame_stored",
        device_id=str(device.pk),
        byte_size=facts.byte_size,
        width=facts.width,
        height=facts.height,
    )
    return frame


def discard_live_frame(device: Device) -> bool:
    """Remove a device's preview frame and its file.

    Called when a device stops being monitored. Retained captures survive
    revocation because they cover a period when monitoring was authorised, but
    a live frame is not evidence and was never meant to outlive the moment it
    showed, so leaving one behind would keep a picture of somebody's screen on
    disk and on the live wall after the device was withdrawn.
    """
    rows, _ = LiveFrame.objects.filter(device=device).delete()

    # The file is removed only once the row deletion commits. Deleting it first
    # would, if the surrounding transaction rolled back, leave a frame row
    # pointing at a picture that no longer exists, and the live wall would show
    # a broken tile for a device that is still being monitored.
    device_id = device.pk
    transaction.on_commit(lambda: get_blob_store().delete_live_frame(device_id))

    if rows:
        logger.info("live_frame_discarded", device_id=str(device.pk))
    return bool(rows)


MAX_GAPS_PER_HEARTBEAT = 20


def record_capture_gaps(device: Device, gaps: list[dict[str, Any]]) -> int:
    """Record stretches of time the agent destroyed before sending.

    Returns how many are now on record, including ones already known, so the
    agent can stop offering them. Reporting an already-recorded gap is normal
    rather than an error: a heartbeat gets retried, and the agent cannot know
    whether the one it never saw a response to arrived.

    Idempotent on the device and the window. Two reports of the same stretch
    converge on one row.
    """
    if not gaps:
        return 0

    recorded = 0

    for gap in gaps[:MAX_GAPS_PER_HEARTBEAT]:
        earliest = gap["earliest_captured_at"]
        latest = gap["latest_captured_at"]

        if latest < earliest:
            # An agent with a confused clock. Refusing the whole heartbeat over
            # it would stop a device reporting at all, so this one gap is
            # skipped and the rest are kept.
            logger.warning(
                "capture_gap_window_backwards",
                device_id=str(device.pk),
                earliest=earliest.isoformat(),
                latest=latest.isoformat(),
            )
            continue

        _, created = CaptureGap.objects.get_or_create(
            device=device,
            earliest_captured_at=earliest,
            latest_captured_at=latest,
            defaults={
                "reason": gap.get("reason", CaptureGap.Reason.QUOTA_EXCEEDED),
                "capture_count": gap["capture_count"],
                "bytes_freed": gap["bytes_freed"],
                "dropped_at": gap["dropped_at"],
            },
        )
        recorded += 1

        if not created:
            continue

        # Recorded as an event as well as a row. The row is what the timeline
        # draws; the event is what tells an administrator that a workstation is
        # losing data, which is a thing to act on rather than only to look at.
        AuditEvent.objects.record(
            "device.captures_dropped",
            target=device,
            detail={
                "hostname": device.hostname,
                "reason": gap.get("reason", CaptureGap.Reason.QUOTA_EXCEEDED),
                "capture_count": gap["capture_count"],
                "bytes_freed": gap["bytes_freed"],
                "window_start": earliest.isoformat(),
                "window_end": latest.isoformat(),
            },
        )
        logger.warning(
            "captures_dropped_on_device",
            device_id=str(device.pk),
            capture_count=gap["capture_count"],
            bytes_freed=gap["bytes_freed"],
        )

    return recorded
