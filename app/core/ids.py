"""Identifiers.

Primary keys are UUIDv7 (RFC 9562): unguessable, and ordered by creation time,
which keeps B-tree indexes compact. Python 3.13 has no `uuid.uuid7()`, so it is
built here. Layout: 48-bit Unix time in ms | version | 12-bit counter | variant |
62 random bits. The counter keeps IDs ordered within one millisecond in this
process (RFC 9562 section 6.2, method 1).
"""

import secrets
import threading
import time
import uuid

_VERSION = 7
_COUNTER_BITS = 12
_COUNTER_MAX = (1 << _COUNTER_BITS) - 1
_lock = threading.Lock()
_last_ms = 0
_counter = 0


def _next_timestamp_and_counter() -> tuple[int, int]:
    global _last_ms, _counter  # noqa: PLW0603  # process-wide monotonic state
    with _lock:
        now_ms = time.time_ns() // 1_000_000
        if now_ms > _last_ms:
            _last_ms = now_ms
            # Start each millisecond at a random point in the lower half, leaving room to count.
            _counter = secrets.randbits(_COUNTER_BITS - 1)
        else:
            # Same millisecond, or the clock went backwards: keep counting from the last ID.
            _counter += 1
            if _counter > _COUNTER_MAX:
                _last_ms += 1
                _counter = secrets.randbits(_COUNTER_BITS - 1)
        return _last_ms, _counter


def new_id() -> uuid.UUID:
    """A new UUIDv7. Later calls in this process always return larger values."""
    unix_ms, counter = _next_timestamp_and_counter()
    value = (unix_ms & ((1 << 48) - 1)) << 80
    value |= _VERSION << 76
    value |= counter << 64
    value |= 0b10 << 62  # RFC 9562 variant
    value |= secrets.randbits(62)
    return uuid.UUID(int=value)


def uuid7_timestamp_ms(value: uuid.UUID) -> int:
    """The Unix time in milliseconds stored in a UUIDv7."""
    return value.int >> 80


def is_uuid7(value: str | uuid.UUID) -> bool:
    """True when `value` is a valid UUID of version 7."""
    try:
        parsed = value if isinstance(value, uuid.UUID) else uuid.UUID(value)
    except ValueError:
        return False
    return parsed.version == _VERSION and parsed.variant == uuid.RFC_4122
