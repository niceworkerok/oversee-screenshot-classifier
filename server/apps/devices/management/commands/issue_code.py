"""Issue an enrolment code, creating the organisation on first run.

Replaces a PowerShell harness that did the same thing through
``manage.py shell``. A command lives in the codebase where the tests are, and
it drops the temp-file and byte-order-mark workarounds that piping Python into
a shell needed on Windows.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.devices.services import issue_enrollment_token
from apps.org.models import Organization
from apps.org.services import NoActivePolicyError, active_policy_for, create_policy

DEFAULT_DISCLOSURE = (
    "This computer is monitored by Oversee during working hours. Screenshots are taken "
    "periodically and kept for the retention period your administrator has set. Your "
    "supervisor can see them, and every time one is opened it is recorded."
)


class Command(BaseCommand):
    help = "Print a single-use enrolment code for a workstation to join."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--org",
            default="oversee",
            help="Organisation slug. Created with an active policy if it does not exist.",
        )
        parser.add_argument(
            "--hours",
            type=int,
            default=1,
            help="How long the code stays usable. Default 1.",
        )
        parser.add_argument(
            "--note",
            default="",
            help="Who or which machine this is for. Shown in the audit trail.",
        )

    def handle(self, *_args: Any, **options: Any) -> None:
        slug = options["org"]
        hours = options["hours"]

        if hours < 1:
            raise CommandError("--hours must be at least 1.")

        organization, created = Organization.objects.get_or_create(
            slug=slug, defaults={"name": slug.replace("-", " ").title()}
        )

        if created:
            self.stdout.write(f"Created organisation '{slug}'.")

        try:
            policy = active_policy_for(organization)
        except NoActivePolicyError:
            # No active policy yet. A first run should leave somebody able to
            # enrol a machine, not reading a traceback about a missing row.
            policy = create_policy(organization, disclosure_text=DEFAULT_DISCLOSURE, activate=True)
            self.stdout.write(f"Created and activated policy version {policy.version}.")

        issued = issue_enrollment_token(
            organization,
            policy,
            note=options["note"],
            lifetime=timedelta(hours=hours),
        )

        # Written to standard output and nowhere else. The code is the entire
        # credential until it is redeemed, it is never stored, and the logging
        # configuration redacts "enrollment_code" precisely so it cannot reach
        # a log file by accident.
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(f"  Enrolment code: {issued.plaintext}"))
        self.stdout.write(f"  Valid for {hours} hour(s), and works once.")
        self.stdout.write("")
