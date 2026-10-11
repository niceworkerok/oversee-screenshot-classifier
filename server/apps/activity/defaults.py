"""A starting set of categories, so the summary is not blank on day one.

These are a guess about a developer workstation and they are meant to be
argued with. They exist because a day that reads "eight hours uncategorised"
teaches nobody anything, and because the fastest way to understand what a rule
does is to look at one that already works.

Written once, when an organization has no categories at all. Running `setup`
again never restores a category somebody deleted or overwrites a rule somebody
edited — the whole feature is that these belong to the administrator, and a
command that quietly undid their edits would take that away.
"""

from __future__ import annotations

from typing import Any

from apps.activity.models import Category, CategoryRule, MatchField
from apps.org.models import Organization

# Position decides which rule wins when two match, so browsing is last: a
# browser is whatever is in the window, and anything more specific should get
# the chance to claim it first.
DEFAULTS: list[dict[str, Any]] = [
    {
        "name": "Development",
        "colour": "#2f6f4f",
        "position": 10,
        "patterns": [
            "Code.exe",
            "devenv.exe",
            "rider64.exe",
            "pycharm64.exe",
            "idea64.exe",
            "WindowsTerminal.exe",
            "powershell.exe",
            "pwsh.exe",
            "cmd.exe",
            "git*.exe",
        ],
    },
    {
        "name": "Communication",
        "colour": "#2d5f8a",
        "position": 20,
        "patterns": ["Teams.exe", "slack.exe", "OUTLOOK.EXE", "Zoom.exe", "Discord.exe"],
    },
    {
        "name": "Documents",
        "colour": "#7a5ea8",
        "position": 30,
        "patterns": ["WINWORD.EXE", "EXCEL.EXE", "POWERPNT.EXE", "notepad.exe", "Acrobat*.exe"],
    },
    {
        "name": "Design",
        "colour": "#a8546a",
        "position": 40,
        "patterns": ["Figma.exe", "Photoshop.exe", "Illustrator.exe", "blender.exe"],
    },
    {
        "name": "Browsing",
        "colour": "#b07d2b",
        "position": 50,
        "patterns": ["chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe"],
    },
]


def seed_default_categories(organization: Organization) -> int:
    """Create the starting categories, but only for an organization with none.

    Returns how many were created, which is zero on every run after the first
    and on any organization whose administrator has already made their own.
    """
    if Category.objects.filter(organization=organization).exists():
        return 0

    created = 0
    for spec in DEFAULTS:
        category = Category.objects.create(
            organization=organization,
            name=spec["name"],
            colour=spec["colour"],
            position=spec["position"],
        )
        CategoryRule.objects.bulk_create(
            CategoryRule(
                category=category,
                field=MatchField.PROCESS,
                pattern=pattern,
                position=(index + 1) * 10,
            )
            for index, pattern in enumerate(spec["patterns"])
        )
        created += 1
    return created
