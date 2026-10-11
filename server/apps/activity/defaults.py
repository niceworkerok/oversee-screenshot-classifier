"""The starting categories, so the summary is not blank on day one.

Named for the activity rather than the tool. An earlier set had a category
called "Googling or AI", which named a mechanism and so could never be a
useful answer to "what was this person doing" — looking something up and
being taught something are different activities whichever site they happen
on.

Written once, when an organization has no categories at all. Running `setup`
again never restores a category somebody deleted or overwrites a rule they
edited: these belong to the administrator, and the fastest way to understand
what a rule does is to change one that already works.

Three limits on what these produce, because the output is a statement about
a person's working day.

Most of this happens in a browser, so most rules match the window title. A
title is whatever the site chose to call itself, so a documentation tab left
open all afternoon counts as research whether or not anybody read it.

Research and Training overlap at the edges. The split here is by site type —
course platforms against documentation, search and Q&A — which is a
convention, not a measurement.

An AI assistant always lands in Research, including when it is being used to
write code. Nothing observable separates the two, and guessing would be
exactly the inference this product refuses to make.
"""

from __future__ import annotations

from typing import Any

from apps.activity.models import Category, CategoryRule, MatchField
from apps.org.models import Organization

# Position decides which rule wins when two match, so the specific categories
# are checked first and Research — which catches the rest of the browser —
# comes last.
DEFAULTS: list[dict[str, Any]] = [
    {
        "name": "Development",
        "colour": "#35e6ff",
        "position": 10,
        "processes": [
            "Code.exe",
            "devenv.exe",
            "rider64.exe",
            "pycharm64.exe",
            "idea64.exe",
            "webstorm64.exe",
            "goland64.exe",
            "clion64.exe",
            "sublime_text.exe",
            "notepad++.exe",
            "WindowsTerminal.exe",
            "powershell.exe",
            "pwsh.exe",
            "cmd.exe",
            "git*.exe",
            "docker*.exe",
            "postman.exe",
            "DataGrip*.exe",
            "ssms.exe",
        ],
        "titles": ["*GitHub*Pull Request*", "*GitLab*Merge request*", "*localhost:*"],
    },
    {
        "name": "Job marketplaces",
        "colour": "#ff9f4f",
        "position": 20,
        "processes": [],
        "titles": [
            "*Upwork*",
            "*Freelancer.com*",
            "*Fiverr*",
            "*Toptal*",
            "*PeoplePerHour*",
            "*LinkedIn*Job*",
            "*Indeed*",
            "*We Work Remotely*",
            "*proposal*",
        ],
    },
    {
        "name": "Training",
        "colour": "#4cd4a0",
        "position": 30,
        "processes": [],
        "titles": [
            "*Udemy*",
            "*Coursera*",
            "*Pluralsight*",
            "*edX*",
            "*freeCodeCamp*",
            "*Codecademy*",
            "*egghead.io*",
            "*Frontend Masters*",
            "*tutorial*",
        ],
    },
    {
        "name": "Communication",
        "colour": "#ffd166",
        "position": 40,
        "processes": [
            "Teams.exe",
            "slack.exe",
            "Discord.exe",
            "Telegram.exe",
            "WhatsApp.exe",
            "OUTLOOK.EXE",
            "Zoom.exe",
        ],
        "titles": ["*Gmail*", "*Google Meet*", "*Slack*", "*Microsoft Teams*", "*Discord*"],
    },
    {
        "name": "Design",
        "colour": "#ff4fb2",
        "position": 50,
        "processes": [
            "Figma.exe",
            "Photoshop.exe",
            "Illustrator.exe",
            "AfterFX.exe",
            "Adobe Premiere Pro.exe",
            "blender.exe",
        ],
        "titles": ["*Figma*", "*Canva*"],
    },
    {
        "name": "Entertainment",
        "colour": "#d98cff",
        "position": 60,
        "processes": [
            "steam.exe",
            "steamwebhelper.exe",
            "EpicGamesLauncher.exe",
            "Battle.net.exe",
            "Spotify.exe",
        ],
        "titles": [
            "*Netflix*",
            "*Twitch*",
            "*Steam*",
            "*Epic Games*",
            "*Facebook*",
            "*Instagram*",
            "*Reddit*",
            "*X. It*s what*",
            "*Solitaire*",
            "*Minecraft*",
        ],
    },
    {
        # Last on purpose. Anything in a browser that nothing above claimed
        # lands here, which makes it the widest set of rules and the least
        # precise answer on the page.
        "name": "Research",
        "colour": "#8b7bff",
        "position": 90,
        "processes": ["chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe"],
        "titles": [
            "*Stack Overflow*",
            "*docs.*",
            "*Documentation*",
            "*Developer*Mozilla*",
            "*W3Schools*",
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
