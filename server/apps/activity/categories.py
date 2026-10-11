"""Deciding which category a window belongs to.

The whole of the product's opinion about what time was worth, and
deliberately not the product's opinion at all: an administrator writes the
names and the rules, both are readable, and the rule that claimed something
travels with it. Nothing here scores, ranks or infers
(`specs/constitution.md` P4, `specs/spec.md` FR-T2).

This module used to also build a day's totals, a timeline and a set of
summary rows. The review surface answers all three from the capture frames
now, so those went: two sources for one number eventually disagree, and the
one with pictures beside it is the one a supervisor will believe.
"""

from __future__ import annotations

from apps.activity.models import Category, CategoryRule
from apps.devices.models import Device


def rules_for(device: Device) -> list[CategoryRule]:
    """Every rule that may speak about this device, in the order they are tried.

    Scoped to the device's own organization. Two organizations' notions of
    what counts as work have nothing to do with each other, and a rule
    leaking across would be a wrong statement about somebody rather than a
    wrong colour.
    """
    return list(
        CategoryRule.objects.filter(category__organization=device.organization)
        .select_related("category")
        .order_by("category__position", "category__name", "position", "pk")
    )


def categorise_window(
    process: str, title: str, rules: list[CategoryRule]
) -> tuple[Category | None, CategoryRule | None]:
    """The first rule that claims this window, and its category.

    First match wins, and the order is the administrator's: category
    position, then rule position. Deliberately not "best match" or "most
    specific" — those need a definition of specific that nobody writing a
    rule would guess, and the point of this feature is that the answer is
    predictable.
    """
    for rule in rules:
        if rule.matches(process, title):
            return rule.category, rule
    return None, None
