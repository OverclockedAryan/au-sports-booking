"""admin_blocks query helpers, compiled for PostgreSQL without a database.

The helpers send bound parameters; values are rendered inline here only to make the SQL readable.
Behaviour against real rows is covered by tests/integration/test_admin_blocks_repository.py.
"""

import uuid
from datetime import date, datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ClauseElement

from app.core.time import IST
from app.repositories import admin_blocks

_PG = postgresql.dialect()  # type: ignore[no-untyped-call]
START = datetime(2026, 12, 14, 17, 0, tzinfo=IST)
END = datetime(2026, 12, 14, 18, 0, tzinfo=IST)


class _NoRows:
    def all(self) -> list[Any]:
        return []


class _RecordingSession:
    """Stands in for AsyncSession: records each statement and returns no rows."""

    def __init__(self) -> None:
        self.statements: list[ClauseElement] = []

    async def scalars(self, statement: ClauseElement) -> _NoRows:
        self.statements.append(statement)
        return _NoRows()

    def where_and_order_by(self) -> str:
        """The recorded statement's SQL from ``WHERE`` on, with values inline."""
        (statement,) = self.statements
        sql = str(statement.compile(dialect=_PG, compile_kwargs={"literal_binds": True}))
        return " ".join(sql[sql.index("WHERE") :].split())


async def test_find_overlapping_uses_a_half_open_range() -> None:
    session = _RecordingSession()

    found = await admin_blocks.find_overlapping(cast(AsyncSession, session), [3, 1], START, END)

    assert found == []
    # A block overlaps [17:00, 18:00) when it starts before 18:00 and ends after 17:00.
    assert session.where_and_order_by() == (
        "WHERE admin_blocks.venue_id IN (3, 1) "
        "AND admin_blocks.start_time < '2026-12-14 18:00:00+05:30' "
        "AND admin_blocks.end_time > '2026-12-14 17:00:00+05:30' "
        "ORDER BY admin_blocks.venue_id, admin_blocks.start_time"
    )


async def test_find_overlapping_can_exclude_blocks_by_id() -> None:
    session = _RecordingSession()
    edited = uuid.UUID("0b6c1e2a-3d4f-4a5b-8c6d-7e8f9a0b1c2d")
    sibling = uuid.UUID("1c7d2f3b-4e5a-4b6c-9d7e-8f9a0b1c2d3e")

    await admin_blocks.find_overlapping(
        cast(AsyncSession, session), [1], START, END, exclude_ids=[edited, sibling]
    )

    assert session.where_and_order_by() == (
        "WHERE admin_blocks.venue_id IN (1) "
        "AND admin_blocks.start_time < '2026-12-14 18:00:00+05:30' "
        "AND admin_blocks.end_time > '2026-12-14 17:00:00+05:30' "
        "AND (admin_blocks.id NOT IN ('0b6c1e2a-3d4f-4a5b-8c6d-7e8f9a0b1c2d', "
        "'1c7d2f3b-4e5a-4b6c-9d7e-8f9a0b1c2d3e')) "
        "ORDER BY admin_blocks.venue_id, admin_blocks.start_time"
    )


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (START.replace(tzinfo=None), END),
        (START, END.replace(tzinfo=None)),
    ],
)
async def test_find_overlapping_rejects_naive_datetimes(start: datetime, end: datetime) -> None:
    session = _RecordingSession()

    with pytest.raises(ValueError, match="timezone-aware"):
        await admin_blocks.find_overlapping(cast(AsyncSession, session), [1], start, end)
    assert session.statements == []


@pytest.mark.parametrize("end", [START, START - timedelta(minutes=15)])
async def test_find_overlapping_rejects_an_empty_or_reversed_range(end: datetime) -> None:
    # The EXCLUDE constraint's tstzrange(start, start) is empty and overlaps nothing; the plain
    # comparison would still return every block around that instant.
    session = _RecordingSession()

    with pytest.raises(ValueError, match="start must be before end"):
        await admin_blocks.find_overlapping(cast(AsyncSession, session), [1], START, end)
    assert session.statements == []


async def test_list_for_day_filters_on_the_stored_ist_date() -> None:
    session = _RecordingSession()

    found = await admin_blocks.list_for_day(cast(AsyncSession, session), [1, 2], date(2026, 12, 14))

    assert found == []
    assert session.where_and_order_by() == (
        "WHERE admin_blocks.venue_id IN (1, 2) AND admin_blocks.block_date = '2026-12-14' "
        "ORDER BY admin_blocks.venue_id, admin_blocks.start_time"
    )


async def test_list_series_orders_by_date() -> None:
    session = _RecordingSession()
    group = uuid.UUID("6f1c2b0e-8a4d-4c1e-9b7a-2d5e3f4a1b6c")

    found = await admin_blocks.list_series(cast(AsyncSession, session), group)

    assert found == []
    assert session.where_and_order_by() == (
        "WHERE admin_blocks.recurrence_group_id = '6f1c2b0e-8a4d-4c1e-9b7a-2d5e3f4a1b6c' "
        "ORDER BY admin_blocks.block_date, admin_blocks.venue_id, admin_blocks.start_time"
    )
