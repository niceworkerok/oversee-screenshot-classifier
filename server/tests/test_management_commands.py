"""The two commands that make the product usable by hand.

`setup` exists because getting started through the Django admin took six
screens, one of which — giving your own account an Oversee profile — is not
obvious and silently leaves you looking at an empty device list if you miss
it. These are tested rather than trusted: they are now the only path in.
"""

from __future__ import annotations

from datetime import UTC, datetime
from io import StringIO

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command

from apps.accounts.models import Role, UserProfile
from apps.captures.models import CaptureGroup, CaptureReason
from apps.org.models import Organization
from apps.org.services import active_policy_for, hash_enrollment_key

pytestmark = pytest.mark.django_db


def run(command: str, *args: str) -> str:
    out = StringIO()
    call_command(command, *args, stdout=out)
    return out.getvalue()


def printed_key(output: str) -> str:
    for line in output.splitlines():
        if "Enrolment key:" in line:
            return line.split("Enrolment key:")[1].strip()
    raise AssertionError(f"no key in output:\n{output}")


class TestSetup:
    def test_a_fresh_database_becomes_a_working_system(self) -> None:
        output = run("setup", "--username", "sam", "--password", "a-long-enough-password")

        organization = Organization.objects.get(slug="oversee")
        policy = active_policy_for(organization)
        user = User.objects.get(username="sam")
        profile = UserProfile.objects.get(user=user)

        assert policy.is_active
        assert policy.disclosure_text
        assert profile.organization == organization
        assert printed_key(output)

    def test_the_account_can_both_review_and_administer(self) -> None:
        """The administrator role, not supervisor, and deliberately.

        The role drives Django's is_staff flag, so a supervisor profile on
        somebody's only account would close the admin site behind them the
        moment this command finished.
        """
        run("setup", "--username", "sam", "--password", "a-long-enough-password")

        user = User.objects.get(username="sam")

        assert UserProfile.objects.get(user=user).role == Role.ADMIN
        assert user.is_staff

    def test_only_the_digest_of_the_key_is_stored(self) -> None:
        """The key is printed once and never recoverable, like the device
        token and for the same reason: this table must not be readable into a
        working credential."""
        key = printed_key(run("setup", "--username", "sam", "--password", "a-long-enough-password"))

        organization = Organization.objects.get(slug="oversee")

        assert organization.enrollment_key_hash == hash_enrollment_key(key)
        assert key not in str(organization.__dict__)

    def test_running_it_again_rotates_the_key_without_duplicating_anything(self) -> None:
        """Which is how a key is rotated: there is no separate command."""
        first = printed_key(
            run("setup", "--username", "sam", "--password", "a-long-enough-password")
        )
        second = printed_key(run("setup", "--no-user"))

        assert first != second
        assert Organization.objects.count() == 1
        assert User.objects.count() == 1
        assert active_policy_for(Organization.objects.get(slug="oversee")).version == 1

    def test_it_shows_what_to_put_in_the_agents_configuration(self) -> None:
        """The command's whole purpose is that nobody types a code, so it has
        to say where the key goes."""
        output = run("setup", "--username", "sam", "--password", "a-long-enough-password")

        assert "oversee.config.json" in output
        assert "serverBaseUrl" in output
        assert "enrolmentKey" in output


class TestWatchCaptures:
    def test_a_suppressed_moment_is_described_rather_than_skipped(self) -> None:
        """A hole in the output would read as a broken agent.

        It is a rule working correctly, and the line has to say which rule.
        """
        from apps.captures.management.commands.watch_captures import Command
        from apps.devices.models import Device

        # Unsaved objects on purpose: describe() only reads what it is given,
        # and a test that needed rows would be slower and would say less.
        group = CaptureGroup(
            device=Device(hostname="DESKTOP-TEST"),
            captured_at=datetime(2026, 10, 10, 9, 0, tzinfo=UTC),
            reason=CaptureReason.INTERVAL,
            suppressed="blocklist",
        )

        line = Command().describe(group)

        assert "DESKTOP-TEST" in line
        assert "no image" in line
        assert "blocklist" in line
