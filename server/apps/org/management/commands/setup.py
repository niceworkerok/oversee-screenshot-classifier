"""Get from a fresh checkout to a working system in one command.

Everything this does could be done through the Django admin site, and that is
exactly the problem: it took six screens, and one of them — giving your own
account an Oversee profile — is not obvious and silently leaves you looking at
an empty device list if you miss it. The admin is for changing things later,
not for getting started.

Run it twice and nothing is duplicated.
"""

from __future__ import annotations

import getpass
from typing import Any

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import Role, UserProfile
from apps.accounts.services import create_profile, set_role
from apps.activity.defaults import seed_default_categories
from apps.org.models import Organization
from apps.org.services import NoActivePolicyError, active_policy_for, create_policy

DEFAULT_DISCLOSURE = (
    "This computer is monitored by Oversee during working hours. Screenshots are taken "
    "periodically and kept for the retention period your administrator has set. Your "
    "supervisor can see them, and every time one is opened it is recorded."
)


class Command(BaseCommand):
    help = "Create the organisation, its capture policy, its categories, and your login."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--org", default="oversee", help="Organisation slug.")
        parser.add_argument("--username", default="", help="Your login. Prompted if omitted.")
        parser.add_argument(
            "--password",
            default="",
            help="Prompted without echo if omitted. Passing it here puts it in your shell history.",
        )
        parser.add_argument(
            "--no-user",
            action="store_true",
            help="Set up the organisation and its rules only; leave accounts alone.",
        )

    def handle(self, *_args: Any, **options: Any) -> None:
        slug = options["org"]

        with transaction.atomic():
            organization, created = Organization.objects.get_or_create(
                slug=slug, defaults={"name": slug.replace("-", " ").title()}
            )
            if created:
                self.stdout.write(f"Created organisation '{slug}'.")

            try:
                policy = active_policy_for(organization)
            except NoActivePolicyError:
                policy = create_policy(
                    organization, disclosure_text=DEFAULT_DISCLOSURE, activate=True
                )
                self.stdout.write(f"Created and activated policy version {policy.version}.")

            made = seed_default_categories(organization)
            if made:
                self.stdout.write(
                    f"Created {made} starting categories. Edit them under Activity in /admin/."
                )

            if not options["no_user"]:
                self._ensure_reviewer(organization, options)

        self._report()

    def _ensure_reviewer(self, organization: Organization, options: dict[str, Any]) -> None:
        """Make an account that can both read screenshots and change settings.

        The administrator role, not supervisor, and deliberately. The role
        drives Django's is_staff flag, so a supervisor profile on your only
        account would close the admin site behind you the moment this
        finished.
        """
        username = options["username"] or input("Username for the review pages: ").strip()
        if not username:
            raise CommandError("A username is needed. Pass --username or --no-user.")

        password = options["password"] or getpass.getpass("Password: ")
        if not password:
            raise CommandError("A password is needed.")

        user, made = User.objects.get_or_create(username=username)
        user.set_password(password)
        user.is_superuser = True
        user.save()

        profile = UserProfile.objects.filter(user=user).first()
        if profile is None:
            create_profile(user=user, organization=organization, role=Role.ADMIN)
        else:
            set_role(profile, Role.ADMIN)

        self.stdout.write(f"{'Created' if made else 'Updated'} '{username}' as an administrator.")

    def _report(self) -> None:
        """Say what an agent needs, which is now only an address."""
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("  Ready. Point an agent at this server:"))
        self.stdout.write("")
        self.stdout.write("  Put the address in oversee.config.json beside the agent's")
        self.stdout.write("  executable (copy oversee.config.example.json, which ships")
        self.stdout.write("  with it):")
        self.stdout.write("")
        self.stdout.write('    { "serverBaseUrl": "https://your-server" }')
        self.stdout.write("")
        self.stdout.write("  Any machine with that file joins on its own, with nothing to")
        self.stdout.write("  type. There is no enrolment key any more: a machine that can")
        self.stdout.write("  reach this server can enrol into it. Keep it off untrusted")
        self.stdout.write("  networks until that control is back.")
        self.stdout.write("")
