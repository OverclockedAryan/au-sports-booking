"""``GET /slots`` takes no row locks (#50): a booking, block or sport edit holding its locks never
stalls the grid, which polls every ~15 s, and rows not yet committed are not counted."""

import asyncio
from datetime import datetime

import pytest
from sqlalchemy import select, text

from app.core.time import IST
from app.models import Sport, User, Venue
from app.repositories.system_settings import get_system_settings
from app.schemas.booking import SlotGridOut
from app.services.slot_grid import get_slot_grid
from tests.conftest import CommittedDb, run_concurrently
from tests.factories import (
    make_block,
    make_booking,
    make_settings,
    make_sport,
    make_student,
    make_venue,
)

pytestmark = [pytest.mark.db, pytest.mark.slow]

NOW = datetime(2026, 12, 14, 7, tzinfo=IST)


def at(h: int) -> datetime:
    return datetime(2026, 12, 14, h, tzinfo=IST)


def nine_and_noon(grid: SlotGridOut) -> list[tuple[int, str]]:
    slots = {s.start: s for s in grid.venues[0].slots}
    return [(slots[at(h)].booked_count, slots[at(h)].state) for h in (9, 12)]


async def test_grid_does_not_wait_for_booking_or_sport_locks(committed_db: CommittedDb) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        sport = await make_sport(setup)
        venue = await make_venue(setup, sport, capacity=1)
        booker = await make_student(setup)
        viewer = await make_student(setup)
        await setup.commit()

    locked = asyncio.Event()
    read = asyncio.Event()

    async def hold_the_strongest_locks() -> None:
        async with committed_db.session() as session, session.begin():
            # The booking order (users -> sports -> venues), with the sport held FOR UPDATE as a
            # sport PATCH does, plus an uncommitted booking and block on the court.
            users = select(User).where(User.id == booker.id).with_for_update(key_share=True)
            await session.execute(users)
            await session.execute(select(Sport).where(Sport.id == sport.id).with_for_update())
            await session.execute(select(Venue).where(Venue.id == venue.id).with_for_update())
            await make_booking(session, booker, venue, at(9))
            await make_block(session, venue, at(12), at(13), reason="Practice")
            locked.set()
            await read.wait()

    async def read_the_grid() -> SlotGridOut:
        await locked.wait()
        try:
            async with committed_db.session() as session:
                # A read that waited on a lock would fail here instead of hanging the test.
                await session.execute(text("SET lock_timeout = '2s'"))
                settings = await get_system_settings(session)
                return await get_slot_grid(session, settings, viewer, sport.id, None, NOW)
        finally:
            read.set()

    held, grid = await run_concurrently(hold_the_strongest_locks(), read_the_grid())

    assert held is None
    assert isinstance(grid, SlotGridOut), grid
    assert nine_and_noon(grid) == [(0, "open"), (0, "open")]  # uncommitted rows are invisible
    async with committed_db.session() as session:
        settings = await get_system_settings(session)
        after = await get_slot_grid(session, settings, viewer, sport.id, None, NOW)
    assert nine_and_noon(after) == [(1, "full"), (0, "blocked")]
