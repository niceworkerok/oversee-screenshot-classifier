"""Time-ordered identifiers.

Captures arrive in a steady stream and are almost always read back by time: a
supervisor opens one device's day, and the retention job sweeps everything
older than a cutoff. Random identifiers scatter those rows across the index, so
a single day's reading touches pages all over the table.

UUIDv7 puts a millisecond timestamp in the high bits, so rows created together
sit together. The identifier is still generated on the client, which is what
makes an upload safely repeatable — the agent names a capture before it has
spoken to the server, and sending it twice converges on one row.

Implemented here rather than taken from a package: the layout is a short,
fixed specification (RFC 9562 §5.7) and the tests below pin every field of it,
which is less to maintain than a dependency.
"""

from __future__ import annotations

import secrets
import time
import uuid

# Bit positions within the 128-bit value, from the specification.
_TIMESTAMP_SHIFT = 80  # 48 bits of Unix milliseconds occupy bits 127..80
_VERSION_SHIFT = 76  # 4 bits
_RAND_A_SHIFT = 64  # 12 bits
_VARIANT_SHIFT = 62  # 2 bits
# The remaining 62 bits are random.

_VERSION = 0x7
_VARIANT = 0b10
_TIMESTAMP_MASK = (1 << 48) - 1


def uuid7() -> uuid.UUID:
    """A UUIDv7: 48 bits of Unix milliseconds, then 74 random bits."""
    timestamp_ms = int(time.time() * 1000) & _TIMESTAMP_MASK
    return _compose(timestamp_ms, secrets.randbits(12), secrets.randbits(62))


def _compose(timestamp_ms: int, rand_a: int, rand_b: int) -> uuid.UUID:
    value = (
        (timestamp_ms << _TIMESTAMP_SHIFT)
        | (_VERSION << _VERSION_SHIFT)
        | (rand_a << _RAND_A_SHIFT)
        | (_VARIANT << _VARIANT_SHIFT)
        | rand_b
    )
    return uuid.UUID(int=value)


def timestamp_ms_of(value: uuid.UUID) -> int:
    """The millisecond timestamp encoded in a UUIDv7.

    Useful for diagnosing a capture whose claimed time looks wrong: this says
    when the agent minted the identifier, independently of the timestamp it
    reported.
    """
    if value.version != 7:
        raise ValueError(f"{value} is a UUIDv{value.version}, not a UUIDv7")
    return value.int >> _TIMESTAMP_SHIFT
