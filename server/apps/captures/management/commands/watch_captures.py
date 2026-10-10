"""Print each capture as it arrives, for watching an agent work.

The quickest way to tell whether the loop is running end to end, until the
dashboard arrives in F1 and F2. Deliberately read-only: it opens nothing and
serves no image, so it is not a way around the rule that every view of a
screenshot is logged.
"""

from __future__ import annotations

import time
from typing import Any

from django.core.management.base import BaseCommand

from apps.captures.models import CaptureGroup


class Command(BaseCommand):
    help = "Watch captures arriving from agents. Ctrl+C to stop."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--every",
            type=int,
            default=5,
            help="Seconds between checks. Default 5.",
        )

    def handle(self, *_args: Any, **options: Any) -> None:
        # Start from what is already there rather than replaying history, so
        # the first thing printed is the next thing that happens.
        last_seen = CaptureGroup.objects.order_by("-received_at").first()
        cursor = last_seen.received_at if last_seen else None

        self.stdout.write("Watching for captures. Ctrl+C to stop.")
        self.stdout.write("")
        self.stdout.flush()

        try:
            while True:
                groups = CaptureGroup.objects.select_related("device").prefetch_related(
                    "screenshots__asset"
                )

                if cursor is not None:
                    groups = groups.filter(received_at__gt=cursor)

                for group in groups.order_by("received_at"):
                    cursor = group.received_at
                    self.stdout.write(self.describe(group))
                    # Flushed per line. Piped output is block-buffered, so
                    # without this a watch shows nothing until it is killed —
                    # which is exactly when you are watching it.
                    self.stdout.flush()

                time.sleep(options["every"])
        except KeyboardInterrupt:
            self.stdout.write("")
            self.stdout.write("Stopped.")

    def describe(self, group: CaptureGroup) -> str:
        """One line per capture moment, including the ones with no picture.

        A suppressed moment is printed rather than skipped, for the same reason
        it is stored rather than dropped: a hole in the output reads as the
        agent being broken when a rule was working correctly.
        """
        when = group.captured_at.strftime("%H:%M:%S")
        who = group.device.hostname

        if group.suppressed:
            return f"{when}  {who}  no image ({group.suppressed})"

        shots = list(group.screenshots.all())
        pixels = ", ".join(f"{s.asset.width}x{s.asset.height}" for s in shots)
        size = sum(s.asset.byte_size for s in shots)
        foreground = group.foreground_process or "unknown"

        return (
            f"{when}  {who}  {len(shots)} screenshot(s)  {pixels}  "
            f"{size:,} bytes  foreground: {foreground}"
        )
