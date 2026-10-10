"""Who the people using Oversee are, and what each of them may do.

Two roles, and they are deliberately narrow. An administrator configures
monitoring but is not expected to sit and read screenshots. A supervisor reads
screenshots but cannot change policy, delete captures, or widen their own
reach.

There was a third, an auditor who could read the audit log and change nothing
at all, so that "who looked at whose screen" was answerable by someone with no
stake in the answer (specs/spec.md FR-D2). It was removed on 2026-10-10 because
this deployment has one person in it and that person cannot audit themselves,
so the role had no holder and no caller. The accountability it existed to serve
is untouched: every view still writes an AccessLog row before the bytes are
sent, and the audit log is still append-only and undeletable from the admin
site. Restoring the role when a second person exists is one line here and one
in ADMIN_SITE_ROLES.

The role on the profile is the authority. Django's own is_staff flag only
controls whether the admin site opens at all, and is kept in step with the
role rather than being set by hand, because two independent switches for the
same permission is how someone ends up with access nobody granted.
"""

from __future__ import annotations

from typing import ClassVar

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.common.validators import validate_timezone
from apps.org.models import Organization


class Role(models.TextChoices):
    ADMIN = "admin", "Administrator"
    SUPERVISOR = "supervisor", "Supervisor"


# Only an administrator may open the Django admin site. A supervisor's work
# happens in the review application, which logs every screenshot they open;
# letting them into the admin site would route around that.
ADMIN_SITE_ROLES = frozenset({Role.ADMIN})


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
