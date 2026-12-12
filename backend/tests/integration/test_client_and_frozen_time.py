"""The ``client`` and ``frozen_time`` fixtures against PostgreSQL (#21)."""

from datetime import datetime, timedelta

import httpx
import pytest
import time_machine
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST, now_ist, now_utc, today_ist
from tests.conftest import FreezeTime
from tests.factories import make_booking, make_student, make_venue

pytestmark = pytest.mark.db

FROZEN = datetime(2026, 12, 11, 17, 5, tzinfo=IST)


async def test_client_reaches_the_app_with_the_test_session(client: httpx.AsyncClient) -> None:
    # /health runs SELECT 1 through get_session, which the fixture points at db_session.
    resp = await client.get("/api/v1/health")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "checks": {"database": "ok"}}
    assert "X-Request-ID" in resp.headers


async def test_client_is_anonymous(client: httpx.AsyncClient) -> None:
    assert not client.cookies
    assert "X-CSRF-Token" not in client.headers


async def test_row_created_in_the_frozen_block_gets_the_frozen_created_at(
    db_session: AsyncSession, frozen_time: FreezeTime
) -> None:
    court = await make_venue(db_session)
    student = await make_student(db_session)

    with frozen_time("2026-12-11T17:05:00+05:30"):
        assert now_ist() == FROZEN
        assert today_ist() == FROZEN.date()
        booking = await make_booking(db_session, student, court, FROZEN + timedelta(minutes=55))

    stored = await db_session.scalar(
        text("SELECT created_at FROM bookings WHERE id = :id"), {"id": booking.id}
    )
    assert stored == FROZEN
    assert not time_machine.escape_hatch.is_travelling()  # real time again after the block


async def test_database_clock_is_not_frozen(
    db_session: AsyncSession, frozen_time: FreezeTime
) -> None:
    frozen_time("2026-12-11T17:05:00+05:30")

    database_now = await db_session.scalar(text("SELECT clock_timestamp()"))
    transaction_now = await db_session.scalar(text("SELECT now()"))

    assert now_utc() == FROZEN
    assert database_now is not None
    assert transaction_now is not None
    assert database_now > FROZEN
    assert transaction_now > FROZEN


async def test_frozen_clock_can_shift_and_move(frozen_time: FreezeTime) -> None:
    clock = frozen_time(FROZEN)
    clock.shift(timedelta(minutes=10))
    assert now_ist() == FROZEN + timedelta(minutes=10)

    clock.move_to("2026-12-12T08:00:00+05:30")
    assert now_ist() == datetime(2026, 12, 12, 8, 0, tzinfo=IST)

    clock.stop()
    clock.stop()  # a second stop does nothing
    assert not time_machine.escape_hatch.is_travelling()
    with pytest.raises(RuntimeError, match="stopped"):
        clock.shift(timedelta(minutes=1))


async def test_ticking_clock_runs_on_from_the_destination(frozen_time: FreezeTime) -> None:
    frozen_time(FROZEN, tick=True)

    assert FROZEN <= now_ist() < FROZEN + timedelta(minutes=1)
