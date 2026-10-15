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
from itertools import batched
from typing import Any

import structlog
from django.db import transaction
from django.db.models import Count, F
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from apps.audit.models import AuditEvent
from apps.captures.models import (
    MAX_CLOCK_SKEW_AHEAD,
    CaptureGap,
    CaptureGroup,
    ImageAsset,
    Screenshot,
)
from apps.common.blobstore import get_blob_store
from apps.common.s3copy import copy_original, delete_original
from apps.devices.models import Device

logger = structlog.get_logger("oversee.captures")

# Ids are fed to the database in batches this size, well under SQLite's
# 1000-deep expression limit, so deleting thousands of captures at once (an age
# purge) never builds an IN list too large to run — the limit that crashed the
# review page before it was paged.
_IN_BATCH = 500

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

    # The copy for the classifier, before the row, for the same reason: if it
    # fails, nothing is recorded and the agent's retry does it again. Skipped
    # when the asset row exists, because the bucket already has these bytes and
    # a second put would classify the same image twice.
    if not ImageAsset.objects.filter(pk=digest).exists():
        copy_original(image_data, digest)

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

        # get_or_create, not create, because the check above is not a lock. Two
        # uploads of the same capture can arrive at once — a retry overlapping
        # the first attempt, or a backlog draining after the server was down —
        # and both pass that check and race to INSERT the same
        # (group, display_index). The unique constraint turns the loser into an
        # IntegrityError, which was surfacing as a 500 and failing the upload.
        # This collapses the race to one row; the loser simply gets it back.
        screenshot, created = Screenshot.objects.get_or_create(
            group=group,
            display_index=display_index,
            defaults={
                "device": device,
                "captured_at": captured_at,
                "is_foreground_display": is_foreground_display,
                "asset": asset,
            },
        )

        if created:
            # Only on a real insert. Counting on the lost race too would leave
            # the asset a reference retention could never clear. F() rather
            # than read-modify-write so concurrent inserts cannot lose a count.
            ImageAsset.objects.filter(pk=asset.pk).update(
                reference_count=F("reference_count") + 1
            )
            Device.objects.filter(pk=device.pk).update(last_capture_at=timezone.now())

    if not created:
        logger.info(
            "capture_already_stored",
            device_id=str(device.pk),
            group_id=str(group.pk),
            display_index=display_index,
        )
        return screenshot, False

    logger.info(
        "capture_stored",
        device_id=str(device.pk),
        group_id=str(group.pk),
        display_index=display_index,
        byte_size=facts.byte_size,
        sha256=digest,
    )
    return screenshot, True


def delete_screenshots(screenshots: Any) -> int:
    """Hard-delete a set of screenshots, and everything left pointing at nothing.

    Takes a queryset, so deleting one capture and deleting a whole day are the
    same code. For each screenshot it removes the row; an image asset no other
    screenshot references then has its file and row removed too, and a capture
    group whose last picture is gone is removed so it does not linger as a
    "nothing recorded" frame.

    The database rows are deleted first and the image files only after the
    transaction commits, so a crash leaves a recoverable orphan file rather than
    a row pointing at a file that is gone (specs/spec.md NFR-6). The caller
    records the deletion in the audit log first, so the fact that it happened
    outlives the pictures (constitution P2).
    """
    rows = list(screenshots.values_list("asset_id", "group_id"))
    if not rows:
        return 0

    asset_ids = {asset_id for asset_id, _ in rows}
    group_ids = {group_id for _, group_id in rows}
    orphaned: list[str] = []

    with transaction.atomic():
        screenshots.delete()

        # Every surviving asset's remaining count. An asset in asset_ids but
        # absent from this is now pointed at by nothing. Batched, because an age
        # purge can touch thousands of assets at once.
        survivors: dict[str, int] = {}
        for batch in batched(asset_ids, _IN_BATCH):
            survivors.update(
                Screenshot.objects.filter(asset_id__in=batch)
                .values("asset_id")
                .annotate(remaining=Count("pk"))
                .values_list("asset_id", "remaining")
            )
        orphaned = [digest for digest in asset_ids if digest not in survivors]
        # Safe now: PROTECT only forbids deleting an asset a screenshot still
        # points at, and after the delete above none of these does.
        for batch in batched(orphaned, _IN_BATCH):
            ImageAsset.objects.filter(pk__in=batch).delete()
        for digest, remaining in survivors.items():
            # Keep the counter honest, since retention reads it. Rare: two
            # screenshots sharing a digest is the exception.
            ImageAsset.objects.filter(pk=digest).update(reference_count=remaining)

        # Groups still holding a screenshot stay; the rest, if they held an
        # image (suppressed=""), are removed so an emptied moment does not
        # render as a "nothing recorded" frame.
        kept: set[Any] = set()
        for batch in batched(group_ids, _IN_BATCH):
            kept.update(
                Screenshot.objects.filter(group_id__in=batch)
                .values_list("group_id", flat=True)
                .distinct()
            )
        empty = [group_id for group_id in group_ids if group_id not in kept]
        for batch in batched(empty, _IN_BATCH):
            CaptureGroup.objects.filter(pk__in=batch, suppressed="").delete()

    store = get_blob_store()
    for digest in orphaned:
        store.delete_all_variants(digest)
        delete_original(digest)

    return len(rows)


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
