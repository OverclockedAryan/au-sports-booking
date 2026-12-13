"""Strict request dates: ``YYYY-MM-DD`` with ASCII digits and nothing else.

Pydantic's lax ``date`` reads ``0`` as 1970-01-01, a Unix time at midnight UTC as its date and
``2026-12-13T00:00`` as 2026-12-13, so a malformed value would quietly show another day. A
query parameter typed ``IsoDate`` gets ``422 VALIDATION_ERROR`` for anything but the plain
calendar date (the Today board, #63; ``GET /slots`` and the activity log still use the lax
``date``).
"""

import re
from datetime import date
from typing import Annotated, Any

from pydantic import BeforeValidator

__all__ = ["IsoDate"]

_PLAIN_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _plain_date(value: Any) -> Any:
    """Let through a ``date`` (not a ``datetime``) or a ``YYYY-MM-DD`` string; refuse the rest.

    Pydantic then parses the string, so an impossible day (``2026-02-30``) is refused too. The
    message never echoes the value.
    """
    if type(value) is date or (isinstance(value, str) and _PLAIN_DATE.fullmatch(value)):
        return value
    raise ValueError("Use a date in the form YYYY-MM-DD.")


IsoDate = Annotated[date, BeforeValidator(_plain_date)]
