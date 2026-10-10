"""The two commands that make the product runnable by hand.

They replaced a 900-line PowerShell harness, so they are tested rather than
trusted: the point of the replacement was fewer moving parts, not fewer
guarantees.
"""

from __future__ import annotations

from datetime import UTC, datetime
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.captures.models import CaptureGroup, CaptureReason
from apps.devices.models import EnrollmentToken
from apps.devices.services import TOKEN_ALPHABET, hash_token, normalize_token
from apps.org.models import Organization
from apps.org.services import active_policy_for

pytestmark = pytest.mark.django_db


def run(command: str, *args: str) -> str:
    out = StringIO()
    call_command(command, *args, stdout=out)
    return out.getvalue()


def printed_code(output: str) -> str:
    for line in output.splitlines():
        if "Enrolment code:" in line:
            return line.split("Enrolment code:")[1].strip()
    raise AssertionError(f"no code in output:\n{output}")


class TestIssueCode:
    def test_first_run_leaves_a_machine_able_to_enrol(self) -> None:
        """A fresh database should not need a Django shell to get started."""
        code = printed_code(run("issue_code"))

        organization = Organization.objects.get(slug="oversee")
        policy = active_policy_for(organization)

        assert policy.is_active
        assert policy.disclosure_text
        assert EnrollmentToken.objects.get(token_hash=hash_token(code)).is_usable

    def test_a_second_run_reuses_the_organisation_and_policy(self) -> None:
        """Running it twice issues another code, not another organisation."""
        first = printed_code(run("issue_code"))
        second = printed_code(run("issue_code"))

        assert first != second
        assert Organization.objects.count() == 1
        assert EnrollmentToken.objects.count() == 2

    def test_the_code_is_one_the_agent_will_accept(self) -> None:
        """The agent checks the shape locally before spending a request."""
        code = normalize_token(printed_code(run("issue_code")))

        assert len(code) == 20
        assert set(code) <= set(TOKEN_ALPHABET)

    def test_the_plaintext_is_not_stored(self) -> None:
        """Only the digest is kept, so this table cannot be read to enrol."""
        code = printed_code(run("issue_code"))
        token = EnrollmentToken.objects.get()

        assert code not in token.token_hash
        assert token.token_hash == hash_token(code)

    def test_a_lifetime_under_an_hour_is_refused(self) -> None:
        with pytest.raises(CommandError):
            run("issue_code", "--hours", "0")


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
