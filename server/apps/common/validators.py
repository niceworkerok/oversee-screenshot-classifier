"""Validators shared across apps."""

from __future__ import annotations

from functools import lru_cache
from zoneinfo import available_timezones

from django.core.exceptions import ValidationError


@lru_cache(maxsize=1)
def _known_timezones() -> frozenset[str]:
    """Cached because available_timezones() walks the tz database each call."""
    return frozenset(available_timezones())


def validate_timezone(value: str) -> None:
    """A timezone must be a real IANA zone name.

    Used for a reviewer's display zone and for the zone a device reports.
    Timestamps are stored in UTC, so a typo here corrupts nothing, but it does
    mean a capture gets read against the wrong wall clock — the sort of error
    noticed during a dispute rather than before one.
    """
    if value not in _known_timezones():
        raise ValidationError(
            f"{value!r} is not a known IANA timezone, for example 'Europe/London'."
        )
