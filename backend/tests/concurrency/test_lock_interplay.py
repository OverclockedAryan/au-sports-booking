"""How ``POST /bookings`` interacts with the row locks other writers hold (#59).

Covers scenario 4 (two courts of one sport do not wait for each other; the sport row is held only
``FOR SHARE``), capacity changes, and the "refused" branch of the block, court closing, sport
closing and ``verified_until`` shortening races (scenarios 8, 13, 14, 15). Each test makes one
side hold a lock in its own open transaction, waits until PostgreSQL reports the booking as a
lock waiter, then commits the writer, so the order is fixed and nothing relies on timing. Run with
``uv run pytest -m concurrency``; every request has its own connection (see ``harness.py``).
"""

import asyncio
from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.errors import ErrorCode
from app.core.time import now_ist
from app.models.user import User
from tests.concurrency.harness import (
    LOCK_WAIT_TIMEOUT_SECONDS,
    Race,
    assert_invariants,
    at,
    confirmed_spots,
    outcome,
    wait_until_lock_waiters,
)
from tests.conftest import CommittedDb
from tests.factories import (
    make_block,
    make_booking,
    make_settings,
    make_sport,
    make_student,
    make_venue,
)

pytestmark = [pytest.mark.db, pytest.mark.slow, pytest.mark.concurrency]

ATTEMPTS = range(5)
NOT_GRANTED = "could not obtain lock"
LOCK_SPORT_SHARE = "SELECT id FROM sports WHERE id = :id FOR SHARE NOWAIT"
LOCK_SPORT_UPDATE = "SELECT id FROM sports WHERE id = :id FOR UPDATE NOWAIT"


@pytest.mark.parametrize("attempt", ATTEMPTS)
async def test_courts_of_one_sport_do_not_wait_for_each_other(
    race: Race, committed_db: CommittedDb, migrated_engine: AsyncEngine, attempt: int
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        sport = await make_sport(setup)
        court_a = await make_venue(setup, sport, capacity=4)
        court_b = await make_venue(setup, sport, capacity=4)
        student_a = await make_student(setup)
        student_b = await make_student(setup)
        await setup.commit()

    async with committed_db.session() as holder:
        await holder.execute(
            text("SELECT id FROM venues WHERE id = :id FOR UPDATE"), {"id": court_a.id}
        )
        booking_a = race.start_booking((student_a, court_a.id, at(10)))
        await wait_until_lock_waiters(migrated_engine, 1)

        # Court A's booking is stuck on its venue row; a booking on court B of the same sport
        # still completes (the 5 s limit only keeps a failure from hanging the suite).
        response_b = await asyncio.wait_for(race.book(student_b, court_b.id, at(10)), 5)
        assert outcome(response_b) == (201, None)
        assert not booking_a.done()

        # The waiting booking holds its sport row FOR SHARE: a sport PATCH (FOR UPDATE) would
        # have to wait, another booking's FOR SHARE does not.
        async with committed_db.session() as probe:
            await probe.execute(text(LOCK_SPORT_SHARE), {"id": sport.id})
            await probe.rollback()
        async with committed_db.session() as probe:
            with pytest.raises(DBAPIError, match=NOT_GRANTED):
                await probe.execute(text(LOCK_SPORT_UPDATE), {"id": sport.id})
        await holder.rollback()

    assert outcome(await booking_a) == (201, None)
    async with committed_db.session() as probe:
        await probe.execute(text(LOCK_SPORT_UPDATE), {"id": sport.id})
        await probe.rollback()
    await assert_invariants(migrated_engine, now=now_ist())


async def _lock_sport_for_update(committed_db: CommittedDb, sport_id: int) -> None:
    """Stand-in for ``PATCH /admin/sports/{id}`` (not built yet): take the sport ``FOR UPDATE``."""
    async with committed_db.session() as writer:
        await writer.execute(
            text("SELECT id FROM sports WHERE id = :id FOR UPDATE"), {"id": sport_id}
        )
        await writer.rollback()


@pytest.mark.parametrize("attempt", ATTEMPTS)
async def test_sport_writer_waits_until_both_courts_bookings_commit(
    race: Race, committed_db: CommittedDb, migrated_engine: AsyncEngine, attempt: int
) -> None:
    """Scenario 4, second half: a sport ``FOR UPDATE`` started meanwhile waits for both bookings.

    Bookings on two courts of one sport are in flight (each holds the sport ``FOR SHARE`` and
    waits on its own court, held by another transaction). A sport writer started now must wait
    until the second of them has committed, not just the first.
    """
    async with committed_db.session() as setup:
        await make_settings(setup)
        sport = await make_sport(setup)
        court_a = await make_venue(setup, sport, capacity=4)
        court_b = await make_venue(setup, sport, capacity=4)
        student_a = await make_student(setup)
        student_b = await make_student(setup)
        await setup.commit()

    hold_venue = text("SELECT id FROM venues WHERE id = :id FOR UPDATE")
    async with committed_db.session() as hold_a, committed_db.session() as hold_b:
        await hold_a.execute(hold_venue, {"id": court_a.id})
        await hold_b.execute(hold_venue, {"id": court_b.id})
        booking_a = race.start_booking((student_a, court_a.id, at(10)))
        booking_b = race.start_booking((student_b, court_b.id, at(10)))
        await wait_until_lock_waiters(migrated_engine, 2)  # both bookings wait on their court
        sport_writer = asyncio.create_task(_lock_sport_for_update(committed_db, sport.id))
        await wait_until_lock_waiters(migrated_engine, 3)  # ...and the writer on the sport

        await hold_a.rollback()
        assert outcome(await asyncio.wait_for(booking_a, LOCK_WAIT_TIMEOUT_SECONDS)) == (201, None)
        assert not sport_writer.done()  # booking B still holds the sport FOR SHARE

        await hold_b.rollback()
        assert outcome(await asyncio.wait_for(booking_b, LOCK_WAIT_TIMEOUT_SECONDS)) == (201, None)

    await asyncio.wait_for(sport_writer, LOCK_WAIT_TIMEOUT_SECONDS)
    await assert_invariants(migrated_engine, now=now_ist())


@pytest.mark.parametrize("attempt", ATTEMPTS)
@pytest.mark.parametrize(
    ("capacity_before", "booked", "capacity_after", "expected"),
    [
        (4, 2, 2, (409, ErrorCode.SLOT_FULL)),  # lowered to the booked count: full, none dropped
        (4, 3, 1, (409, ErrorCode.SLOT_FULL)),  # lowered below the booked count: still full
        (2, 2, 3, (201, None)),  # raised: the new spot opens at once
    ],
)
async def test_booking_sees_a_capacity_change_committed_ahead_of_it(
    race: Race,
    committed_db: CommittedDb,
    migrated_engine: AsyncEngine,
    attempt: int,
    capacity_before: int,
    booked: int,
    capacity_after: int,
    expected: tuple[int, str | None],
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        court = await make_venue(setup, capacity=capacity_before)
        for _ in range(booked):
            await make_booking(setup, await make_student(setup), court, at(10))
        newcomer = await make_student(setup)
        await setup.commit()

    async with committed_db.session() as holder:
        await holder.execute(
            text("UPDATE venues SET capacity = :capacity WHERE id = :id"),
            {"capacity": capacity_after, "id": court.id},
        )
        booking = race.start_booking((newcomer, court.id, at(10)))
        await wait_until_lock_waiters(migrated_engine, 1)
        await holder.commit()

    assert outcome(await booking) == expected
    spots = await confirmed_spots(migrated_engine, court.id, at(10))
    assert len(spots) == booked + (1 if expected[0] == 201 else 0)  # bookings are never dropped
    await assert_invariants(migrated_engine, now=now_ist(), check_capacity=False)


async def _held_writer_then_booking(
    race: Race,
    committed_db: CommittedDb,
    engine: AsyncEngine,
    *,
    writer_sql: str,
    params: dict[str, object],
    student: User,
    venue_id: int,
    day: int,
) -> tuple[int, str | None]:
    """Hold ``writer_sql`` open, wait for the booking to queue behind it, commit, return outcome."""
    async with committed_db.session() as holder:
        await holder.execute(text(writer_sql), params)
        booking = race.start_booking((student, venue_id, at(10, day)))
        await wait_until_lock_waiters(engine, 1)
        await holder.commit()
    return outcome(await booking)


@pytest.mark.parametrize("attempt", ATTEMPTS)
@pytest.mark.parametrize("closing", ["court", "sport"])
async def test_booking_is_refused_once_the_court_or_sport_closed(
    race: Race,
    committed_db: CommittedDb,
    migrated_engine: AsyncEngine,
    attempt: int,
    closing: str,
) -> None:
    """The booking re-reads court and sport under its locks and sees the closing that won."""
    async with committed_db.session() as setup:
        await make_settings(setup)
        sport = await make_sport(setup)
        court = await make_venue(setup, sport, capacity=4)
        student = await make_student(setup)
        await setup.commit()

    close_sql, row_id = (
        ("UPDATE venues SET is_active = false WHERE id = :id", court.id)
        if closing == "court"
        else ("UPDATE sports SET is_active = false WHERE id = :id", sport.id)
    )
    got = await _held_writer_then_booking(
        race,
        committed_db,
        migrated_engine,
        writer_sql=close_sql,
        params={"id": row_id},
        student=student,
        venue_id=court.id,
        day=14,
    )

    assert got == (409, ErrorCode.SLOT_UNAVAILABLE)
    assert await confirmed_spots(migrated_engine, court.id, at(10)) == []
    await assert_invariants(migrated_engine, now=now_ist())


@pytest.mark.parametrize("attempt", ATTEMPTS)
async def test_booking_is_refused_once_verified_until_was_shortened(
    race: Race,
    committed_db: CommittedDb,
    migrated_engine: AsyncEngine,
    attempt: int,
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup, advance_booking_days=1)
        court = await make_venue(setup, capacity=4)
        student = await make_student(setup)
        await setup.commit()

    got = await _held_writer_then_booking(
        race,
        committed_db,
        migrated_engine,
        writer_sql="UPDATE users SET verified_until = :until WHERE id = :id",
        params={"until": date(2026, 12, 14), "id": student.id},
        student=student,
        venue_id=court.id,
        day=15,  # a day after the new end
    )

    assert got == (403, ErrorCode.ACCOUNT_UNVERIFIED)
    assert await confirmed_spots(migrated_engine, court.id, at(10, 15)) == []
    await assert_invariants(migrated_engine, now=now_ist())


@pytest.mark.parametrize("attempt", ATTEMPTS)
async def test_booking_is_refused_once_a_block_committed_under_the_court_lock(
    race: Race,
    committed_db: CommittedDb,
    migrated_engine: AsyncEngine,
    attempt: int,
) -> None:
    """The block writer locks the court first (as the block save does), then inserts the row."""
    async with committed_db.session() as setup:
        await make_settings(setup)
        court = await make_venue(setup, capacity=4)
        student = await make_student(setup)
        await setup.commit()

    async with committed_db.session() as writer:
        await writer.execute(
            text("SELECT id FROM venues WHERE id = :id FOR UPDATE"), {"id": court.id}
        )
        await make_block(writer, court, at(9), at(12), reason="Maintenance")
        booking = race.start_booking((student, court.id, at(10)))
        await wait_until_lock_waiters(migrated_engine, 1)
        await writer.commit()

    assert outcome(await booking) == (409, ErrorCode.SLOT_UNAVAILABLE)
    assert await confirmed_spots(migrated_engine, court.id, at(10)) == []
    await assert_invariants(migrated_engine, now=now_ist())
