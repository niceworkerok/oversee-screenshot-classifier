"""Where screenshot bytes live.

Images are addressed by the SHA-256 of their contents rather than by a name.
Three consequences, all of them useful here:

Writing is idempotent. An agent that retries an upload produces the same
digest, so the second write lands on the same path and overwrites identical
bytes. There is no partial-duplicate state to reason about.

Identical images are stored once. A developer staring at the same editor
window for an hour produces many identical frames, and this collapses them
without a separate deduplication step.

Nothing a client sends reaches the filesystem. A path is derived only from a
digest that has been checked to be 64 hexadecimal characters, so there is no
string an agent can send that escapes the store.

This is a named seam (specs/constitution.md P9): the local-filesystem
implementation is the V1 shortcut, and object storage replaces it by
implementing the same protocol.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from typing import BinaryIO, Protocol

import structlog
from django.conf import settings

logger = structlog.get_logger("oversee.blobstore")

DIGEST_PATTERN = re.compile(r"\A[0-9a-f]{64}\Z")

# Original plus the sizes derived from it. A variant is part of the path, so
# the set is closed: an unknown variant is a bug, not a new directory.
VARIANTS = ("original", "thumb", "preview")
DEFAULT_VARIANT = "original"


class InvalidDigestError(ValueError):
    """The digest is not 64 lowercase hexadecimal characters.

    Raised before any path is built. This is the check that makes path
    traversal impossible rather than unlikely.
    """


class UnknownVariantError(ValueError):
    """The variant is not one this store knows."""


class InvalidDeviceIdError(ValueError):
    """The device id is not a UUID.

    Checked for the same reason a digest is: the value ends up in a path.
    """


def validate_digest(digest: str) -> str:
    if not isinstance(digest, str) or not DIGEST_PATTERN.match(digest):
        raise InvalidDigestError(
            "A blob digest must be 64 lowercase hex characters; "
            f"got {type(digest).__name__} of length {len(digest) if isinstance(digest, str) else 0}"
        )
    return digest


def validate_variant(variant: str) -> str:
    if variant not in VARIANTS:
        raise UnknownVariantError(f"{variant!r} is not one of {VARIANTS}")
    return variant


# Windows lets a virus scanner or the search indexer hold a just-written file
# open for a few milliseconds, during which a rename fails with "the process
# cannot access the file because it is being used by another process". This was
# not theoretical: it broke a real upload the first time the endpoint was
# driven against a running server.
#
# Retrying briefly is the remedy. The alternative is losing a capture for a
# reason nothing in this codebase controls, and the agent would retry the whole
# upload over the network to work around a 50-millisecond local lock.
RENAME_ATTEMPTS = 5
RENAME_BACKOFF_SECONDS = 0.05


def _replace_with_retry(source: Path, destination: Path) -> None:
    for attempt in range(RENAME_ATTEMPTS):
        try:
            source.replace(destination)
        except PermissionError:
            if attempt == RENAME_ATTEMPTS - 1:
                logger.exception(
                    "blob_rename_failed_after_retries",
                    attempts=RENAME_ATTEMPTS,
                    destination=destination.name,
                )
                raise
            time.sleep(RENAME_BACKOFF_SECONDS * (attempt + 1))
        else:
            return


class BlobStore(Protocol):
    """What the rest of the application needs from image storage."""

    def path_for(self, digest: str, variant: str = DEFAULT_VARIANT) -> Path: ...

    def exists(self, digest: str, variant: str = DEFAULT_VARIANT) -> bool: ...

    def store_bytes(self, data: bytes, digest: str, variant: str = DEFAULT_VARIANT) -> Path: ...

    def promote(self, source: Path, digest: str, variant: str = DEFAULT_VARIANT) -> Path: ...

    def open(self, digest: str, variant: str = DEFAULT_VARIANT) -> BinaryIO: ...

    def delete(self, digest: str, variant: str = DEFAULT_VARIANT) -> bool: ...

    def size_of(self, digest: str, variant: str = DEFAULT_VARIANT) -> int: ...

    def temporary_path(self, suffix: str = "") -> Path: ...

    # The preview stream. Addressed by device rather than by digest, so it is
    # part of what storage must provide rather than a detail of one backend.
    def live_frame_path(self, device_id: uuid.UUID | str) -> Path: ...

    def store_live_frame(self, data: bytes, device_id: uuid.UUID | str) -> Path: ...

    def delete_live_frame(self, device_id: uuid.UUID | str) -> bool: ...


class LocalFileSystemBlobStore:
    """Blobs under a directory, fanned out two levels deep.

    The fan-out keeps any one directory to a few thousand entries. Ten devices
    at a minute apiece produce roughly 5,000 images a day, and a single flat
    directory holding a month of those is slow to list and unpleasant to
    inspect by hand.

    The root must be outside any static root. These bytes are served only by a
    view that records the access first, so a path the web server could reach
    directly would be a way around that (specs/constitution.md P2).
    """

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def path_for(self, digest: str, variant: str = DEFAULT_VARIANT) -> Path:
        validate_digest(digest)
        validate_variant(variant)
        if variant == DEFAULT_VARIANT:
            return self.root / "blobs" / digest[:2] / digest[2:4] / f"{digest}.webp"
        return self.root / "derived" / variant / digest[:2] / f"{digest}.webp"

    def exists(self, digest: str, variant: str = DEFAULT_VARIANT) -> bool:
        return self.path_for(digest, variant).is_file()

    def size_of(self, digest: str, variant: str = DEFAULT_VARIANT) -> int:
        return self.path_for(digest, variant).stat().st_size

    def temporary_path(self, suffix: str = "") -> Path:
        """A scratch path on the same filesystem as the blobs.

        Same filesystem matters: promotion is a rename, which is atomic within
        a filesystem and a copy across one. A half-copied image that the
        database already points at is the failure this avoids.
        """
        tmp_root = self.root / "tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        handle, name = tempfile.mkstemp(dir=tmp_root, suffix=suffix)
        os.close(handle)
        return Path(name)

    def store_bytes(self, data: bytes, digest: str, variant: str = DEFAULT_VARIANT) -> Path:
        """Write bytes, then move them into place."""
        destination = self.path_for(digest, variant)
        temporary = self.temporary_path(suffix=".part")
        try:
            temporary.write_bytes(data)
            return self._move_into_place(temporary, destination)
        finally:
            # Cleanup must not raise. A scratch file still held by a scanner is
            # untidiness that the reaper clears; an exception here would turn a
            # stored capture into a failed request.
            with suppress(OSError):
                temporary.unlink(missing_ok=True)

    def promote(self, source: Path, digest: str, variant: str = DEFAULT_VARIANT) -> Path:
        """Move an already-written file into place.

        Used by upload handling, which streams to a temporary file while
        computing the digest and only then knows where the file belongs.
        """
        return self._move_into_place(Path(source), self.path_for(digest, variant))

    def _move_into_place(self, source: Path, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        # A rename, atomic within a filesystem, overwriting silently. Silent
        # overwrite is right here: the bytes are identical by construction, so
        # a concurrent write of the same digest is not a conflict.
        _replace_with_retry(source, destination)
        return destination

    def open(self, digest: str, variant: str = DEFAULT_VARIANT) -> BinaryIO:
        return self.path_for(digest, variant).open("rb")

    def delete(self, digest: str, variant: str = DEFAULT_VARIANT) -> bool:
        """Remove one variant. Returns whether anything was there."""
        path = self.path_for(digest, variant)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        return True

    def delete_all_variants(self, digest: str) -> int:
        """Remove every variant of a blob. Used by retention."""
        return sum(1 for variant in VARIANTS if self.delete(digest, variant))

    def live_frame_path(self, device_id: uuid.UUID | str) -> Path:
        """Where a device's newest preview frame sits.

        Keyed by device, not by content digest, and so deliberately outside the
        content-addressed tree. A live frame is replaced constantly, and if it
        shared a path with a retained capture that happened to be identical,
        overwriting or deleting one would damage the other.
        """
        return self.root / "live" / f"{self._device_key(device_id)}.webp"

    def store_live_frame(self, data: bytes, device_id: uuid.UUID | str) -> Path:
        """Replace a device's preview frame."""
        temporary = self.temporary_path(suffix=".live")
        try:
            temporary.write_bytes(data)
            return self._move_into_place(temporary, self.live_frame_path(device_id))
        finally:
            # Cleanup must not raise. A scratch file still held by a scanner is
            # untidiness that the reaper clears; an exception here would turn a
            # stored capture into a failed request.
            with suppress(OSError):
                temporary.unlink(missing_ok=True)

    def delete_live_frame(self, device_id: uuid.UUID | str) -> bool:
        path = self.live_frame_path(device_id)
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        return True

    @staticmethod
    def _device_key(device_id: uuid.UUID | str) -> str:
        """A device id reduced to bare hex.

        Parsed as a UUID rather than trusted as a string, for the same reason
        digests are validated: this value ends up in a path.
        """
        try:
            return uuid.UUID(str(device_id)).hex
        except (ValueError, AttributeError, TypeError) as exc:
            raise InvalidDeviceIdError(f"{device_id!r} is not a device id") from exc

    def iter_digests(self) -> Iterator[str]:
        """Every original blob present on disk.

        For reconciliation: a file with no database row is wasted space, and a
        row with no file is a broken image a reviewer will meet.
        """
        blobs = self.root / "blobs"
        if not blobs.is_dir():
            return
        for path in blobs.rglob("*.webp"):
            if DIGEST_PATTERN.match(path.stem):
                yield path.stem

    def clear_temporary(self) -> int:
        """Delete leftover scratch files, e.g. from an interrupted upload."""
        tmp_root = self.root / "tmp"
        if not tmp_root.is_dir():
            return 0
        removed = 0
        for path in tmp_root.iterdir():
            if path.is_file():
                path.unlink(missing_ok=True)
                removed += 1
            elif path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        return removed


def get_blob_store() -> BlobStore:
    """The store the application should use.

    A function rather than a module-level instance so a test can point
    MEDIA_ROOT elsewhere and have the change take effect.
    """
    return LocalFileSystemBlobStore(settings.MEDIA_ROOT)
