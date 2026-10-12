"""Put a built agent, or the stop tool, where workstations can download it.

Run after building the client:

    dotnet publish client/Oversee.Agent/Oversee.Agent.csproj -c Release \
        --artifacts-path build/agent -o build/agent/out
    python manage.py publish_agent --file build/agent/out/Oversee.Agent.exe --release-version 0.1.0

The version is passed in rather than read out of the executable. Reading it
would mean a Windows-only dependency on pywin32 for one string that the build
already knows, and a publish step that only works on the machine that built it
is worse than one argument.

The file is copied in under its own digest rather than its name, so two builds
with the same name cannot overwrite each other and the bytes behind a download
link never change after the fact. Publishing the same bytes twice is not an
error: it re-marks that release current and says so, which is what somebody
re-running a build that changed nothing expects.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.devices.models import AgentRelease, AgentReleaseKind

# Read in blocks rather than whole: a self-contained build is tens of
# megabytes and there is no reason to hold one in memory.
BLOCK = 1024 * 1024


class Command(BaseCommand):
    help = "Publish a built agent or stop tool for download."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--file", required=True, help="Path to the built .exe.")
        parser.add_argument(
            "--kind",
            default=AgentReleaseKind.AGENT,
            choices=[kind.value for kind in AgentReleaseKind],
            help="What this program is. Defaults to the monitoring agent.",
        )
        # Not --version: every Django command already has one, and adding a
        # second is an argparse conflict at startup rather than at use.
        parser.add_argument(
            "--release-version",
            default="",
            help="What to call this build. Taken from the project file by the caller.",
        )
        parser.add_argument(
            "--name",
            default="",
            help="What the download is called. Defaults to the file's own name.",
        )

    def handle(self, *args: Any, **options: Any) -> None:  # noqa: ARG002
        source = Path(options["file"]).expanduser().resolve()
        if not source.is_file():
            raise CommandError(f"No file at {source}")

        digest = _digest_of(source)
        size = source.stat().st_size
        kind = options["kind"]
        version = options["release_version"] or "unknown"
        name = options["name"] or source.name

        root = Path(settings.AGENT_DIST_ROOT)
        root.mkdir(parents=True, exist_ok=True)
        stored = root / f"{kind}-{digest}{source.suffix}"
        if not stored.exists():
            # Copied beside and renamed, so a reader never sees a half-written
            # file at the final path.
            partial = stored.with_suffix(stored.suffix + ".partial")
            shutil.copyfile(source, partial)
            partial.replace(stored)

        with transaction.atomic():
            release, made = AgentRelease.objects.get_or_create(
                kind=kind,
                sha256=digest,
                defaults={
                    "version": version,
                    "filename": name,
                    "size_bytes": size,
                },
            )
            # Deactivate first: the constraint allows one current release per
            # kind, so the other order would fail.
            AgentRelease.objects.filter(kind=kind, is_current=True).exclude(pk=release.pk).update(
                is_current=False
            )
            if not release.is_current:
                release.is_current = True
                release.save(update_fields=["is_current"])

        word = "Published" if made else "Re-marked current"
        self.stdout.write(
            self.style.SUCCESS(
                f"{word} {release.get_kind_display().lower()} {release.version} "
                f"as {name}, {release.size_mb} MB, sha256 {digest[:16]}…"
            )
        )
        self.stdout.write(f"  stored at {stored}")


def _digest_of(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(BLOCK):
            sha.update(chunk)
    return sha.hexdigest()
