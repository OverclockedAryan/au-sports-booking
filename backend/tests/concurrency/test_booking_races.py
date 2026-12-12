"""``POST /bookings`` races on real PostgreSQL (#59, scenarios 1-3, 5 and 6).

Run locally with ``uv run pytest -m concurrency`` (PostgreSQL 16 and ``TEST_DATABASE_URL``, see
tests/conftest.py). Each request needs its own connection and transaction: a shared session
would run the statements one after another and prove nothing (see ``harness.py``). Every
scenario runs five times, each on freshly truncated tables.

Each scenario also asserts that ``book_spot``'s unique-index backstop never fired
(``backstop_hits``): the indexes alone turn a race into one 201 and the rest 409s too, so
without that check scenarios 1 and 2 still pass with the venue lock removed. Checked with scratch
edits in the #170 review: without the venue lock, scenarios 1, 2 and 3 fail (1 and 2 only through
this check); with the sport row locked ``FOR UPDATE``, scenario 4 (``test_lock_interplay.py``)
fails.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.errors import ErrorCode
from app.core.time import now_ist
from tests.concurrency.harness import (
    Race,
    assert_invariants,
    at,
    confirmed_spots,
    tally,
)
from tests.conftest import CommittedDb
from tests.factories import make_booking, make_settings, make_sport, make_student, make_venue

pytestmark = [pytest.mark.db, pytest.mark.slow, pytest.mark.concurrency]

ATTEMPTS = range(5)
SLOT_FULL = (409, ErrorCode.SLOT_FULL)


@pytest.mark.parametrize("attempt", ATTEMPTS)
async def test_whole_court_has_one_winner(
    race: Race,
    committed_db: CommittedDb,
    migrated_engine: AsyncEngine,
    backstop_hits: list[str],
    attempt: int,
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        court = await make_venue(setup, capacity=1)
        students = [await make_student(setup) for _ in range(10)]
        await setup.commit()

    responses = await race.fire([(s, court.id, at(10)) for s in students])

    assert tally(responses) == {(201, None): 1, SLOT_FULL: 9}
    assert await confirmed_spots(migrated_engine, court.id, at(10)) == [1]
    await assert_invariants(migrated_engine, now=now_ist())
    assert backstop_hits == []  # the locks decided, not the unique indexes


@pytest.mark.parametrize("attempt", ATTEMPTS)
async def test_last_spot_has_one_winner(
    race: Race,
    committed_db: CommittedDb,
    migrated_engine: AsyncEngine,
    backstop_hits: list[str],
    attempt: int,
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        court = await make_venue(setup, capacity=4)
        for _ in range(3):
            await make_booking(setup, await make_student(setup), court, at(10))
        students = [await make_student(setup) for _ in range(8)]
        await setup.commit()

    responses = await race.fire([(s, court.id, at(10)) for s in students])

    assert tally(responses) == {(201, None): 1, SLOT_FULL: 7}
    assert await confirmed_spots(migrated_engine, court.id, at(10)) == [1, 2, 3, 4]
    await assert_invariants(migrated_engine, now=now_ist())
    assert backstop_hits == []  # the locks decided, not the unique indexes


@pytest.mark.parametrize("attempt", ATTEMPTS)
async def test_filling_from_empty_gives_distinct_spots(
    race: Race,
    committed_db: CommittedDb,
    migrated_engine: AsyncEngine,
    backstop_hits: list[str],
    attempt: int,
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        court = await make_venue(setup, capacity=4)
        students = [await make_student(setup) for _ in range(10)]
        await setup.commit()

    responses = await race.fire([(s, court.id, at(10)) for s in students])

    assert tally(responses) == {(201, None): 4, SLOT_FULL: 6}
    won = sorted(r.json()["spot_no"] for r in responses if r.status_code == 201)
    assert won == [1, 2, 3, 4]
    assert await confirmed_spots(migrated_engine, court.id, at(10)) == [1, 2, 3, 4]
    await assert_invariants(migrated_engine, now=now_ist())
    assert backstop_hits == []  # the locks decided, not the unique indexes


@pytest.mark.parametrize("attempt", ATTEMPTS)
async def test_same_student_gets_one_spot_per_slot(
    race: Race,
    committed_db: CommittedDb,
    migrated_engine: AsyncEngine,
    backstop_hits: list[str],
    attempt: int,
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        court = await make_venue(setup, capacity=4)
        student = await make_student(setup)
        await setup.commit()

    responses = await race.fire([(student, court.id, at(10)) for _ in range(5)])

    assert tally(responses) == {
        (201, None): 1,
        (409, ErrorCode.ALREADY_BOOKED_THIS_SLOT): 4,
    }
    assert await confirmed_spots(migrated_engine, court.id, at(10)) == [1]
    await assert_invariants(migrated_engine, now=now_ist())
    assert backstop_hits == []  # the locks decided, not the unique indexes


@pytest.mark.parametrize("attempt", ATTEMPTS)
async def test_per_sport_quota_race_on_two_courts(
    race: Race,
    committed_db: CommittedDb,
    migrated_engine: AsyncEngine,
    backstop_hits: list[str],
    attempt: int,
) -> None:
    """Quota 1 per sport: two courts of one sport at different times, one student."""
    async with committed_db.session() as setup:
        await make_settings(setup, default_daily_quota=1)
        sport = await make_sport(setup)
        court_a = await make_venue(setup, sport, capacity=4)
        court_b = await make_venue(setup, sport, capacity=4)
        student = await make_student(setup)
        await setup.commit()

    responses = await race.fire([(student, court_a.id, at(10)), (student, court_b.id, at(12))])

    assert tally(responses) == {(201, None): 1, (409, ErrorCode.QUOTA_EXCEEDED): 1}
    await assert_invariants(migrated_engine, now=now_ist())
    assert backstop_hits == []  # the locks decided, not the unique indexes


@pytest.mark.parametrize("attempt", ATTEMPTS)
async def test_max_courts_per_day_race_across_two_sports(
    race: Race,
    committed_db: CommittedDb,
    migrated_engine: AsyncEngine,
    backstop_hits: list[str],
    attempt: int,
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup, default_daily_quota=1, max_courts_per_day=1)
        court_a = await make_venue(setup, capacity=4)
        court_b = await make_venue(setup, capacity=4)
        student = await make_student(setup)
        await setup.commit()

    responses = await race.fire([(student, court_a.id, at(10)), (student, court_b.id, at(12))])

    assert tally(responses) == {(201, None): 1, (409, ErrorCode.QUOTA_EXCEEDED): 1}
    await assert_invariants(migrated_engine, now=now_ist())
    assert backstop_hits == []  # the locks decided, not the unique indexes
