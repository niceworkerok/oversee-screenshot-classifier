"""UUIDv7 generation.

Hand-written, so every field of the layout is pinned here. A wrong version
nibble or variant bit would still produce a usable-looking identifier, and the
problem would only surface as poor index locality or a library rejecting the
value much later.
"""

from __future__ import annotations

import time
import uuid

import pytest

from apps.common.ids import timestamp_ms_of, uuid7


class TestLayout:
    def test_version_is_seven(self) -> None:
        assert uuid7().version == 7

    def test_variant_is_rfc_4122(self) -> None:
        """Bits 63..62 must be 0b10, or other tooling will not read it as a
        standard UUID."""
        assert (uuid7().int >> 62) & 0b11 == 0b10

    def test_it_is_a_real_uuid_object(self) -> None:
        assert isinstance(uuid7(), uuid.UUID)

    def test_the_string_form_round_trips(self) -> None:
        value = uuid7()

        assert uuid.UUID(str(value)) == value


class TestTimestamp:
    def test_the_timestamp_is_close_to_now(self) -> None:
        before = int(time.time() * 1000)
        value = uuid7()
        after = int(time.time() * 1000)

        assert before <= timestamp_ms_of(value) <= after

    def test_later_identifiers_sort_after_earlier_ones(self) -> None:
        """The whole point: rows created together sit together in the index."""
        first = uuid7()
        time.sleep(0.005)
        second = uuid7()

        assert first < second
        assert str(first) < str(second)

    def test_a_sequence_stays_in_order_across_milliseconds(self) -> None:
        values = []
        for _ in range(5):
            values.append(uuid7())
            time.sleep(0.003)

        assert values == sorted(values)

    def test_reading_the_timestamp_rejects_other_versions(self) -> None:
        with pytest.raises(ValueError, match="UUIDv4"):
            timestamp_ms_of(uuid.uuid4())


class TestUniqueness:
    def test_many_calls_produce_distinct_values(self) -> None:
        """74 random bits per millisecond, so a collision within one
        millisecond is not a practical concern."""
        values = {uuid7() for _ in range(10_000)}

        assert len(values) == 10_000

    def test_values_within_one_millisecond_still_differ(self) -> None:
        values = [uuid7() for _ in range(100)]
        same_ms = {timestamp_ms_of(value) for value in values}

        assert len(same_ms) < len(values), "expected several in the same millisecond"
        assert len(set(values)) == len(values)
