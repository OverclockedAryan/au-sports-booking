"""``GET /admin/home`` read while students book and while other transactions hold locks (#62).

Every request has its own connection and transaction (see ``harness.py``). Home is read-only and
takes no locks: it must never wait for a booking, a block save or a staff change, and every body
must stay within what the committed rows allow. The numbers that come from one query
(``starting_soon``, ``spots_free_today`` and ``spots_offered_today`` all come from today's
``CONFIRMED`` bookings read once) must agree with each other in every body.
"""

import asyncio

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.errors import ErrorCode
from app.models import Booking, Sport, SystemSettings, User, Venue
from app.models.enums import BookingStatus, Role, VerificationStatus
from tests.concurrency.harness import Race, at, tally
from tests.conftest import CommittedDb, run_concurrently
from tests.factories import (
    make_block,
    make_booking,
    make_settings,
    make_staff,
    make_student,
    make_venue,
)

pytestmark = [pytest.mark.db, pytest.mark.slow, pytest.mark.concurrency]

HOME = "/api/v1/admin/home"
CAPACITY = 4
SLOTS = 12  # 08:00-20:00, hourly


async def _read(race: Race, staff: User) -> httpx.Response:
    async with race.client(staff) as client:
        return await client.get(HOME)


@pytest.mark.parametrize("attempt", range(2))
async def test_home_reads_racing_bookings_never_wait_and_stay_within_bounds(
    race: Race, committed_db: CommittedDb, attempt: int
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        court = await make_venue(setup, capacity=CAPACITY)
        await make_booking(setup, await make_student(setup), court, at(10))
        await make_booking(
            setup, await make_student(setup), court, at(10), status=BookingStatus.NO_SHOW
        )
        students = [await make_student(setup) for _ in range(6)]
        staff = await make_staff(setup, role=Role.SUPER_ADMIN)
        await setup.commit()

    bookings = [race.book(student, court.id, at(10)) for student in students]
    reads = [_read(race, staff) for _ in range(6)]
    coros = [c for pair in zip(bookings, reads, strict=True) for c in pair]
    race._barrier = asyncio.Barrier(len(coros))
    try:
        results = await run_concurrently(*coros)
    finally:
        race._barrier = None

    responses: list[httpx.Response] = []
    for result in results:
        assert isinstance(result, httpx.Response), f"request raised {result!r}"
        responses.append(result)
    booked, read = responses[0::2], responses[1::2]
    assert tally(booked) == {(201, None): 3, (409, ErrorCode.SLOT_FULL): 3}
    for response in read:
        assert response.status_code == 200, response.text
        today = response.json()["today"]
        # 07:00: every slot is still ahead. The 10:00 slot holds 1 to 4 CONFIRMED players.
        assert today["spots_offered_today"] == SLOTS * CAPACITY
        assert SLOTS * CAPACITY - 4 <= today["spots_free_today"] <= SLOTS * CAPACITY - 1
        assert 2 <= today["bookings_today"] <= 5
        assert today["no_shows_today"] == 1
        soon = response.json()["starting_soon"]
        assert (soon["start"], soon["spots_free"], soon["players"]) == (
            at(8).isoformat(),
            CAPACITY,
            0,
        )

    final = (await _read(race, staff)).json()["today"]
    assert (final["spots_free_today"], final["bookings_today"]) == (SLOTS * CAPACITY - 4, 5)


async def test_home_never_waits_for_rows_locked_by_other_transactions(
    race: Race, committed_db: CommittedDb, migrated_engine: AsyncEngine
) -> None:
    """A booking, a block save, a court close and a staff change in flight hold these locks;
    Home reads every one of those rows and must answer at once."""
    async with committed_db.session() as setup:
        await make_settings(setup)
        court = await make_venue(setup, capacity=CAPACITY)
        await make_booking(setup, await make_student(setup), court, at(10))
        await make_block(setup, court, at(9, day=15), at(10, day=15))
        await make_student(setup, status=VerificationStatus.PENDING)
        staff = await make_staff(setup, role=Role.SUPER_ADMIN)
        await setup.commit()

    async with committed_db.session() as locker:
        await locker.execute(select(SystemSettings).with_for_update())
        await locker.execute(select(Sport).with_for_update())
        await locker.execute(select(Venue).order_by(Venue.id).with_for_update())
        await locker.execute(select(Booking).order_by(Booking.id).with_for_update())
        await locker.execute(select(User).order_by(User.id).with_for_update(key_share=True))
        await locker.execute(text("LOCK TABLE admin_blocks IN SHARE ROW EXCLUSIVE MODE"))

        response = await asyncio.wait_for(_read(race, staff), timeout=10)

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ids_waiting"]["count"] == 1
        assert body["upcoming_blocks"]["count_next_7_days"] == 1
        assert body["today"]["bookings_today"] == 1
        await locker.rollback()
