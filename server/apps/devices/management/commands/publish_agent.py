"""Put a built agent where workstations can download it.

Run after building the client, baking in the address this server is reached at
so the download needs no config file and a developer has nothing to edit:

    dotnet publish client/Oversee.Agent/Oversee.Agent.csproj -c Release \
        -p:OverseeServerUrl=https://your-server \
        --artifacts-path build/agent -o build/agent/out
    python manage.py publish_agent --file build/agent/out/Oversee.Agent.exe --release-version 0.1.0

OverseeServerUrl is the address developers' agents connect to — your public
https URL, or your office LAN address like http://192.168.1.50:8000. It is
compiled into the exe, so the download is one file with the server already
inside it. Omit it only for a local build you will run with a config file
beside it yourself.

The single-file, self-contained settings live in Oversee.Agent.csproj, so the
plain publish command above produces the one ~170 MB exe this ships. Do not
hand out the exe from build/agent/out by any other route: a build made without
those settings leaves a tiny launcher that needs its sibling .dll files beside
it, and the download only ever carries the exe.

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

from apps.devices.models import AgentRelease

# Read in blocks rather than whole: a self-contained build is tens of
# megabytes and there is no reason to hold one in memory.
BLOCK = 1024 * 1024


class Command(BaseCommand):
    help = "Publish a built agent for download."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--file", required=True, help="Path to the built .exe.")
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
        version = options["release_version"] or "unknown"
        name = options["name"] or source.name

        root = Path(settings.AGENT_DIST_ROOT)
        root.mkdir(parents=True, exist_ok=True)
        stored = root / f"{digest}{source.suffix}"
        if not stored.exists():
            # Copied beside and renamed, so a reader never sees a half-written
            # file at the final path.
            partial = stored.with_suffix(stored.suffix + ".partial")
            shutil.copyfile(source, partial)
            partial.replace(stored)

        with transaction.atomic():
            release, made = AgentRelease.objects.get_or_create(
                sha256=digest,
                defaults={
                    "version": version,
                    "filename": name,
                    "size_bytes": size,
                },
            )
            # Deactivate first: the constraint allows one current release, so
            # the other order would fail.
            AgentRelease.objects.filter(is_current=True).exclude(pk=release.pk).update(
                is_current=False
            )
            if not release.is_current:
                release.is_current = True
                release.save(update_fields=["is_current"])

        word = "Published" if made else "Re-marked current"
        self.stdout.write(
            self.style.SUCCESS(
                f"{word} agent {release.version} "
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
