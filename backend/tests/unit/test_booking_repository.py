"""Booking repository helpers without a database: spot picking and the overlap query (#15)."""

import re
from datetime import datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from app.core.time import IST
from app.repositories.bookings import (
    count_confirmed_overlapping,
    lowest_free_spot,
    taken_spot_numbers,
)

START = datetime(2026, 12, 14, 17, 0, tzinfo=IST)
END = START + timedelta(hours=1)


@pytest.mark.parametrize(
    ("taken", "capacity", "expected"),
    [
        ({1, 3}, 4, 2),
        ({1, 2}, 2, None),
        ({1, 2, 3, 4, 5}, 4, None),  # capacity was lowered after these were booked
        (set(), 1, 1),
        (set(), 4, 1),
        ({2, 3}, 4, 1),
        ({1, 2, 3}, 4, 4),
        ({1}, 1, None),
        ({5, 6}, 4, 1),  # numbers above the capacity are ignored
    ],
)
def test_lowest_free_spot(taken: set[int], capacity: int, expected: int | None) -> None:
    assert lowest_free_spot(taken, capacity) == expected


def test_lowest_free_spot_does_not_change_taken() -> None:
    taken = {1, 3}
    lowest_free_spot(taken, 4)
    assert taken == {1, 3}


class _Result:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one(self) -> Any:
        return self._value

    def all(self) -> Any:
        return self._value


class _RecordingSession:
    """Stands in for ``AsyncSession``: records each statement and returns a canned result."""

    def __init__(self, value: Any) -> None:
        self.value = value
        self.statements: list[Select[Any]] = []

    async def execute(self, statement: Select[Any]) -> _Result:
        self.statements.append(statement)
        return _Result(self.value)

    async def scalars(self, statement: Select[Any]) -> _Result:
        self.statements.append(statement)
        return _Result(self.value)


def _where_clause(statement: Select[Any]) -> tuple[str, dict[str, Any]]:
    compiled = statement.compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
    sql = " ".join(str(compiled).split())
    # The PostgreSQL dialects render bind casts such as "%(x)s::INTEGER"; drop them.
    where = re.sub(
        r"::(INTEGER|TIMESTAMP WITH TIME ZONE|VARCHAR\(\d+\))", "", sql.split(" WHERE ")[1]
    )
    return where, dict(compiled.params)


def _assert_half_open_confirmed_overlap(statement: Select[Any]) -> None:
    where, params = _where_clause(statement)
    assert where == (
        "bookings.venue_id = %(venue_id_1)s AND bookings.status = %(status_1)s "
        "AND bookings.start_time < %(start_time_1)s AND bookings.end_time > %(end_time_1)s"
    )
    assert params == {
        "venue_id_1": 7,
        "status_1": "CONFIRMED",
        "start_time_1": END,  # an existing booking must start before the slot ends ...
        "end_time_1": START,  # ... and end after it starts, so touching slots don't count
    }


async def test_count_confirmed_overlapping_uses_the_half_open_overlap() -> None:
    session = _RecordingSession(3)

    count = await count_confirmed_overlapping(cast(AsyncSession, session), 7, START, END)

    assert count == 3
    [statement] = session.statements
    assert " ".join(str(statement).split()).startswith("SELECT count(*) AS count_1 FROM bookings")
    _assert_half_open_confirmed_overlap(statement)


async def test_taken_spot_numbers_uses_the_half_open_overlap() -> None:
    session = _RecordingSession([1, 3, 3])

    spots = await taken_spot_numbers(cast(AsyncSession, session), 7, START, END)

    assert spots == {1, 3}
    [statement] = session.statements
    assert " ".join(str(statement).split()).startswith("SELECT bookings.spot_no FROM bookings")
    _assert_half_open_confirmed_overlap(statement)


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (START.replace(tzinfo=None), END),
        (START, END.replace(tzinfo=None)),
    ],
)
async def test_naive_datetimes_are_rejected(start: datetime, end: datetime) -> None:
    session = _RecordingSession(0)

    with pytest.raises(ValueError, match="timezone-aware"):
        await count_confirmed_overlapping(cast(AsyncSession, session), 7, start, end)
    with pytest.raises(ValueError, match="timezone-aware"):
        await taken_spot_numbers(cast(AsyncSession, session), 7, start, end)
    assert session.statements == []


@pytest.mark.parametrize("end", [START, START - timedelta(minutes=15)])
async def test_an_empty_or_reversed_range_is_rejected(end: datetime) -> None:
    # [start, start) is empty and overlaps nothing, but "start_time < end AND end_time > start"
    # would still count every booking around that instant; a reversed range is a caller error.
    session = _RecordingSession(0)

    with pytest.raises(ValueError, match="start must be before end"):
        await count_confirmed_overlapping(cast(AsyncSession, session), 7, START, end)
    with pytest.raises(ValueError, match="start must be before end"):
        await taken_spot_numbers(cast(AsyncSession, session), 7, START, end)
    assert session.statements == []
