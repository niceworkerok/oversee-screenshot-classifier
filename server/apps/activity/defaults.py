"""The starting categories, so the summary is not blank on day one.

Six names, set by the owner on 2026-10-11, covering what a developer
workstation is actually doing. They are a starting point and they are meant
to be argued with: the fastest way to understand what a rule does is to look
at one that already works and change it.

Written once, when an organization has no categories at all. Running `setup`
again never restores a category somebody deleted or overwrites a rule they
edited — the whole feature is that these belong to the administrator.

Two things about this particular set are worth knowing before trusting the
numbers it produces.

Most of these happen in a browser, so most of the rules match on the window
title rather than the process. A title is what the site chose to call itself,
so a rule is only as good as that: a tab left open on a documentation page
counts as learning whether or not anybody is reading it.

"Googling or AI" and "Learning" overlap by construction — the same ChatGPT
tab can be either, and nothing observable separates them. Order decides it,
and the order here puts learning first only when the title names a
documentation site. Everything else on an AI site lands in Googling or AI.
Anybody reading the split should know it is a convention, not a measurement.
"""

from __future__ import annotations

from typing import Any

from apps.activity.models import Category, CategoryRule, MatchField
from apps.org.models import Organization

# Position decides which rule wins when two match, so the most specific
# categories are checked first and the browser catch-alls last.
DEFAULTS: list[dict[str, Any]] = [
    {
        "name": "Code",
        "colour": "#35e6ff",
        "position": 10,
        "processes": [
            "Code.exe",
            "devenv.exe",
            "rider64.exe",
            "pycharm64.exe",
            "idea64.exe",
            "webstorm64.exe",
            "sublime_text.exe",
            "WindowsTerminal.exe",
            "powershell.exe",
            "pwsh.exe",
            "cmd.exe",
            "git*.exe",
            "docker*.exe",
        ],
        "titles": ["*Visual Studio Code*", "* — github.com*", "*GitHub*Pull Request*"],
    },
    {
        "name": "Job bidding",
        "colour": "#ffd166",
        "position": 20,
        "processes": [],
        "titles": [
            "*Upwork*",
            "*Freelancer.com*",
            "*Fiverr*",
            "*Toptal*",
            "*LinkedIn*Jobs*",
            "*Indeed*",
            "*We Work Remotely*",
            "*proposal*",
        ],
    },
    {
        "name": "Learning",
        "colour": "#8b7bff",
        "position": 30,
        "processes": [],
        "titles": [
            "*docs.*",
            "*Documentation*",
            "*Developer*Mozilla*",
            "*Stack Overflow*",
            "*W3Schools*",
            "*Udemy*",
            "*Coursera*",
            "*freeCodeCamp*",
            "*Tutorial*",
            "*YouTube*tutorial*",
        ],
    },
    {
        "name": "Chatting",
        "colour": "#4cd4a0",
        "position": 40,
        "processes": ["Teams.exe", "slack.exe", "Discord.exe", "Telegram.exe", "WhatsApp.exe"],
        "titles": ["*Slack*", "*Microsoft Teams*", "*Discord*", "*WhatsApp*", "*Telegram*"],
    },
    {
        "name": "Gaming",
        "colour": "#ff4fb2",
        "position": 50,
        "processes": ["steam.exe", "steamwebhelper.exe", "EpicGamesLauncher.exe", "Battle.net.exe"],
        "titles": ["*Steam*", "*Epic Games*", "*Twitch*", "*Solitaire*", "*Minecraft*"],
    },
    {
        # Last on purpose. Anything in a browser that nothing above claimed
        # ends up here, which is why it is the widest set of rules and the
        # least precise answer on the page.
        "name": "Googling or AI",
        "colour": "#9aa3ad",
        "position": 90,
        "processes": ["chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe"],
        "titles": [
            "*Google Search*",
            "*ChatGPT*",
            "*Claude*",
            "*Gemini*",
            "*Perplexity*",
            "*Copilot*",
        ],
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
        rules = [
            CategoryRule(
                category=category,
                field=MatchField.PROCESS,
                pattern=pattern,
                position=(index + 1) * 10,
            )
            for index, pattern in enumerate(spec["processes"])
        ]
        rules += [
            CategoryRule(
                category=category,
                field=MatchField.TITLE,
                pattern=pattern,
                position=500 + (index + 1) * 10,
            )
            for index, pattern in enumerate(spec["titles"])
        ]
        CategoryRule.objects.bulk_create(rules)
        created += 1
    return created
