#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""

from __future__ import annotations

import os
import sys


def main() -> None:
    # Development is the default so `manage.py` is safe to run without setup.
    # Production must be selected explicitly, via DJANGO_SETTINGS_MODULE or
    # --settings=oversee.settings.prod.
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "oversee.settings.dev")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:  # pragma: no cover - environment problem, not logic
        raise ImportError(
            "Couldn't import Django. Is it installed and is your virtual "
            "environment active? Try `uv sync`."
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
