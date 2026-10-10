"""Collapse the access-and-refresh pair into one device token.

Written by hand rather than generated, so the data step is explicit: every
credential issued under the old scheme is revoked. Those rows were minted under
different rules — some had already been exchanged and were only kept as
evidence of reuse — and carrying them forward would let a spent credential
authenticate. Enrolled machines enrol again, which is the honest cost of
changing what a credential means.
"""

from __future__ import annotations

from django.db import migrations, models
from django.utils import timezone


def revoke_credentials_from_the_old_scheme(apps, schema_editor):  # type: ignore[no-untyped-def]
    DeviceCredential = apps.get_model("devices", "DeviceCredential")
    DeviceCredential.objects.filter(revoked_at__isnull=True).update(revoked_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [("devices", "0003_heartbeat")]

    operations = [
        migrations.RunPython(
            revoke_credentials_from_the_old_scheme,
            # Nothing to undo: un-revoking a credential the new scheme has
            # already handed out would be worse than leaving it revoked.
            migrations.RunPython.noop,
        ),
        migrations.RemoveField(model_name="devicecredential", name="rotated_to"),
        migrations.RemoveField(model_name="devicecredential", name="used_at"),
        migrations.RemoveField(model_name="devicecredential", name="expires_at"),
        migrations.RenameField(
            model_name="devicecredential",
            old_name="refresh_token_hash",
            new_name="token_hash",
        ),
        migrations.AlterField(
            model_name="devicecredential",
            name="token_hash",
            field=models.CharField(editable=False, max_length=64, unique=True),
        ),
    ]
