"""``GET /admin/bookings/roster`` read while students book the same slot (#55).

Every request has its own connection and transaction (see ``harness.py``) and waits at one
barrier with its transaction open, so the roster reads really run between the bookings' writes.
The roster takes no locks: it must never wait for a booking, and every body it returns must be
consistent with itself, because ``booked_count``, ``spots_left`` and ``players`` all come from one
bookings query.
"""

import asyncio

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.errors import ErrorCode
from app.core.time import now_ist
from app.models import User, Venue
from app.models.enums import BookingStatus, Role
from tests.concurrency.harness import Race, assert_invariants, at, confirmed_spots, tally
from tests.conftest import CommittedDb, run_concurrently
from tests.factories import make_booking, make_settings, make_staff, make_student, make_venue

pytestmark = [pytest.mark.db, pytest.mark.slow, pytest.mark.concurrency]

ROSTER = "/api/v1/admin/bookings/roster"
CAPACITY = 4


async def _read(race: Race, staff: User, court: Venue) -> httpx.Response:
    async with race.client(staff) as client:
        return await client.get(ROSTER, params={"venue_id": court.id, "start": at(10).isoformat()})


def _assert_consistent(body: dict[str, object]) -> None:
    players = body["players"]
    assert isinstance(players, list)
    confirmed = [p for p in players if p["status"] == "CONFIRMED"]
    no_shows = [p for p in players if p["status"] == "NO_SHOW"]
    assert players == confirmed + no_shows
    assert body["booked_count"] == len(confirmed)
    assert body["no_show_count"] == len(no_shows) == 1
    assert body["spots_left"] == max(CAPACITY - len(confirmed), 0)
    spots = [p["spot_no"] for p in confirmed]
    assert spots == sorted(spots) and len(set(spots)) == len(spots)
    assert 1 <= len(confirmed) <= CAPACITY


@pytest.mark.parametrize("attempt", range(3))
async def test_roster_reads_racing_bookings_are_consistent_and_never_wait(
    race: Race, committed_db: CommittedDb, migrated_engine: AsyncEngine, attempt: int
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        court = await make_venue(setup, capacity=CAPACITY)
        await make_booking(setup, await make_student(setup), court, at(10))
        await make_booking(
            setup, await make_student(setup), court, at(10), status=BookingStatus.NO_SHOW
        )
        students = [await make_student(setup) for _ in range(6)]
        staff = await make_staff(setup, role=Role.VIEW_ONLY)
        await setup.commit()

    bookings = [race.book(student, court.id, at(10)) for student in students]
    reads = [_read(race, staff, court) for _ in range(6)]
    # Interleave so reads and writes reach the barrier mixed, then all start together.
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
    assert [r.status_code for r in read] == [200] * len(read)
    for response in read:
        _assert_consistent(response.json())

    final = await _read(race, staff, court)
    _assert_consistent(final.json())
    assert final.json()["booked_count"] == CAPACITY
    assert await confirmed_spots(migrated_engine, court.id, at(10)) == [1, 2, 3, 4]
    await assert_invariants(migrated_engine, now=now_ist())
