"""Who the people using Oversee are, and what each of them may do.

Three roles, and they are deliberately narrow. An administrator configures
monitoring but is not expected to sit and read screenshots. A supervisor reads
screenshots but cannot change policy, delete captures, or widen their own
reach. An auditor can read the audit log and change nothing at all, which is
what makes "who looked at whose screen" answerable by someone with no stake in
the answer (specs/spec.md FR-D2).

The role on the profile is the authority. Django's own is_staff flag only
controls whether the admin site opens at all, and is kept in step with the
role rather than being set by hand, because two independent switches for the
same permission is how someone ends up with access nobody granted.
"""

from __future__ import annotations

from functools import lru_cache
from typing import ClassVar
from zoneinfo import available_timezones

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from apps.org.models import Organization


class Role(models.TextChoices):
    ADMIN = "admin", "Administrator"
    SUPERVISOR = "supervisor", "Supervisor"
    AUDITOR = "auditor", "Auditor"


# Roles that may open the Django admin site at all. A supervisor's work happens
# in the review application, which logs every screenshot they open; letting
# them into the admin site would route around that.
ADMIN_SITE_ROLES = frozenset({Role.ADMIN, Role.AUDITOR})


@lru_cache(maxsize=1)
def _known_timezones() -> frozenset[str]:
    """Cached because available_timezones() walks the tz database each call."""
    return frozenset(available_timezones())


def validate_timezone(value: str) -> None:
    """A display timezone must be a real IANA zone name.

    Timestamps are stored in UTC and rendered per viewer, so a typo here does
    not corrupt data, but it does mean a reviewer reads a capture against the
    wrong wall clock. That is the sort of error that gets noticed during a
    dispute rather than before one.
    """
    if value not in _known_timezones():
        raise ValidationError(
            f"{value!r} is not a known IANA timezone, for example 'Europe/London'."
        )


class UserProfile(models.Model):
    """Oversee's view of a Django user: which organization, and which role."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="oversee_profile",
    )
    # PROTECT, not CASCADE: deleting an organization must not quietly delete
    # the accounts of the people who worked there, along with the record of
    # what they looked at.
    organization = models.ForeignKey(
        Organization,
        on_delete=models.PROTECT,
        related_name="members",
    )
    role = models.CharField(max_length=20, choices=Role.choices)
    display_timezone = models.CharField(
        max_length=64,
        default="UTC",
        validators=[validate_timezone],
        help_text="Timezone this person's screens are rendered in. Storage stays UTC.",
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering: ClassVar[list[str]] = ["user__username"]

    def __str__(self) -> str:
        return f"{self.user} ({self.get_role_display()})"

    @property
    def is_admin(self) -> bool:
        return self.role == Role.ADMIN

    @property
    def is_supervisor(self) -> bool:
        return self.role == Role.SUPERVISOR

    @property
    def is_auditor(self) -> bool:
        return self.role == Role.AUDITOR

    @property
    def may_open_admin_site(self) -> bool:
        return self.role in ADMIN_SITE_ROLES

    @property
    def is_enabled(self) -> bool:
        """Whether this person may use Oversee at all.

        Read from the Django user rather than duplicated here. A second
        enable/disable switch would eventually disagree with the first, and the
        safe-looking answer is not always the one that wins.
        """
        return bool(self.user.is_active)
