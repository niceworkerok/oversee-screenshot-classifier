"""Rename the default "Development" category to "Coding".

The supervisor's vocabulary now says Coding, so the category that catches
editors and terminals follows. Only the untouched default is renamed: a
category someone deliberately called "Development", or an organisation that
already has a "Coding" category, is left exactly as it is, because the name is
the administrator's to choose (see apps/activity/defaults.py).
"""

from __future__ import annotations

from django.db import migrations


def _rename(apps, schema_editor):
    Category = apps.get_model("activity", "Category")
    taken = set(
        Category.objects.filter(name="Coding").values_list("organization_id", flat=True)
    )
    for category in Category.objects.filter(name="Development"):
        # The (organization, name) pair is unique; skip any org that already
        # has a Coding category rather than crash the whole migration.
        if category.organization_id not in taken:
            category.name = "Coding"
            category.save(update_fields=["name"])
            taken.add(category.organization_id)


def _back(apps, schema_editor):
    Category = apps.get_model("activity", "Category")
    taken = set(
        Category.objects.filter(name="Development").values_list("organization_id", flat=True)
    )
    for category in Category.objects.filter(name="Coding"):
        if category.organization_id not in taken:
            category.name = "Development"
            category.save(update_fields=["name"])
            taken.add(category.organization_id)


class Migration(migrations.Migration):
    dependencies = [
        ("activity", "0003_drop_paused_kind"),
    ]

    operations = [
        migrations.RunPython(_rename, _back),
    ]
