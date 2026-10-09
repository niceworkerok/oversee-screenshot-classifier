"""Fixtures every test file gets.

Deliberately almost empty. Shared fixtures make a test harder to read, because
the reader has to look somewhere else to find out what the world looks like, so
the bar for putting something here is that leaving it out would make tests
wrong rather than merely longer.
"""

from __future__ import annotations

import pytest
from django.core.cache import cache


@pytest.fixture(autouse=True)
def _clear_throttle_counters() -> None:
    """Reset rate-limit counters between tests.

    DRF keeps throttle counts in the Django cache, which is process-wide and
    survives a test. Without this, the fifth test in a file that enrols a
    device gets a 429 from the requests the first four made, and the failure
    lands on whichever test happens to run fifth. That is the kind of
    order-dependent flake that gets a real test deleted for being unreliable.
    """
    cache.clear()
