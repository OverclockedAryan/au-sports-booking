"""Convert Python values to plain JSON for ``JSONB`` columns (``audit_logs.details``,
``email_outbox.payload``)."""

import math
import uuid
from collections.abc import Mapping
from datetime import date, datetime, time
from enum import Enum

from app.core.time import to_ist

type JSONValue = str | int | float | bool | list[JSONValue] | dict[str, JSONValue] | None


def to_jsonb(value: object) -> JSONValue:
    """Return ``value`` as plain JSON types, recursing into mappings and sequences.

    Enum members become their value, ``UUID`` its canonical string, ``date`` and ``time`` ISO 8601,
    and ``datetime`` ISO 8601 in IST (naive datetimes are rejected). Tuples and lists become lists;
    sets become lists sorted by their text. Strings containing NUL (U+0000), which JSONB cannot
    store, raise ``ValueError``; anything else unsupported raises ``TypeError`` (the messages name
    the problem or the type, never the value).
    """
    if isinstance(value, Enum):
        return to_jsonb(value.value)
    if isinstance(value, str):
        _reject_nul(value)
        return value
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("JSONB cannot store NaN or infinity.")
        return value
    if isinstance(value, datetime):  # before date: datetime is a date subclass
        return to_ist(value).isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Mapping):
        return to_jsonb_object(value)
    if isinstance(value, (list, tuple)):
        return [to_jsonb(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [to_jsonb(item) for item in sorted(value, key=str)]
    raise TypeError(f"Cannot store a {type(value).__name__} in a JSONB column.")


def _reject_nul(text: str) -> None:
    """PostgreSQL text and JSONB cannot hold U+0000; asyncpg would fail only at flush (22P05)."""
    if "\x00" in text:
        raise ValueError("JSONB cannot store a NUL character (U+0000).")


def to_jsonb_object(mapping: Mapping[str, object]) -> dict[str, JSONValue]:
    """Return ``mapping`` as a JSON object; keys must be strings (or string enum members)."""
    result: dict[str, JSONValue] = {}
    for key, item in mapping.items():
        # Checked at run time too: nested mappings arrive untyped.
        if not isinstance(key, str):
            raise TypeError(f"JSONB object keys must be strings, not {type(key).__name__}.")
        # A (str, Enum) member's str() is "Cls.NAME", not its value.
        name: str = key.value if isinstance(key, Enum) else key
        _reject_nul(name)
        result[name] = to_jsonb(item)
    return result
