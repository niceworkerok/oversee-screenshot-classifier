"""Readiness checks.

These answer one question: can this process accept a capture upload right now?
That needs a writable database, a writable blob directory, and disk headroom.

Results never carry a filesystem path or a hostname. The probes are
unauthenticated, so anything they return is public.
"""

from __future__ import annotations

import os
import shutil
import uuid
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import structlog
from django.conf import settings
from django.db import connection, transaction

logger = structlog.get_logger("oversee.health")


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str = ""


def check_database_writable() -> CheckResult:
    """Confirm the database accepts a write, not merely a read.

    SQLite is configured with transaction_mode=IMMEDIATE, so opening an atomic
    block takes the write lock up front; a read-only or locked database fails
    here. The file permission check is a SQLite-only belt-and-braces step,
    skipped for any other backend where NAME is not a path.
    """
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute("SELECT 1")
    except Exception as exc:
        logger.warning("readyz_database_failed", error=str(exc))
        return CheckResult("database", ok=False, detail="database is not writable")

    name = str(settings.DATABASES["default"].get("NAME", ""))
    if "sqlite" in settings.DATABASES["default"].get("ENGINE", ""):
        path = Path(name)
        if path.exists() and not os.access(path, os.W_OK):
            return CheckResult("database", ok=False, detail="database file is read-only")

    return CheckResult("database", ok=True)


def check_media_root_writable() -> CheckResult:
    """Create and remove a probe file under MEDIA_ROOT.

    Writing is the only honest test: a directory can exist, and report the
    right permission bits, and still reject a write on a full or read-only
    mount.
    """
    media_root = Path(settings.MEDIA_ROOT)
    probe = media_root / f".readyz-{uuid.uuid4().hex}"
    try:
        media_root.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"ok")
    except OSError as exc:
        logger.warning("readyz_media_failed", error=str(exc))
        return CheckResult("media_root", ok=False, detail="media root is not writable")
    finally:
        # Cleanup must not raise. On Windows a virus scanner or the search
        # indexer can hold a just-written file for a moment, and an exception
        # here would turn a readiness answer into a 500 — the probe would stop
        # reporting precisely when something is wrong with the volume. The
        # probe name is unique, so a leaked file is harmless untidiness.
        with suppress(OSError):
            probe.unlink(missing_ok=True)

    return CheckResult("media_root", ok=True)


def check_disk_headroom() -> CheckResult:
    """Refuse readiness above OVERSEE_MAX_DISK_PCT.

    Going not-ready before the volume is full is what lets agents keep
    spooling and retrying instead of losing captures (specs/spec.md R2).
    """
    limit = int(settings.OVERSEE_MAX_DISK_PCT)
    target = Path(settings.MEDIA_ROOT)
    if not target.exists():
        target = Path(settings.BASE_DIR)

    try:
        usage = shutil.disk_usage(target)
    except OSError as exc:
        logger.warning("readyz_disk_failed", error=str(exc))
        return CheckResult("disk", ok=False, detail="disk usage could not be read")

    used_pct = round(usage.used / usage.total * 100, 1) if usage.total else 100.0
    if used_pct >= limit:
        return CheckResult("disk", ok=False, detail=f"disk at {used_pct}%, limit {limit}%")

    return CheckResult("disk", ok=True, detail=f"disk at {used_pct}%, limit {limit}%")


READINESS_CHECKS = (
    check_database_writable,
    check_media_root_writable,
    check_disk_headroom,
)


def run_readiness_checks() -> list[CheckResult]:
    """Run every check. All of them run even if an earlier one fails, so one
    probe reports every problem rather than only the first."""
    return [check() for check in READINESS_CHECKS]
