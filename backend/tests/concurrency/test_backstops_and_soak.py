"""Unique-index backstops and a soak run for ``POST /bookings`` (#59, scenarios 10 and 11).

Run with ``uv run pytest -m concurrency``; every request has its own connection (``harness.py``).
The soak sends 200 seeded-random bookings in four waves of 50 (one connection each; PostgreSQL's
default ``max_connections`` is 100). Cancel, no-show, undo and block operations are not part of
it yet: their endpoints are not built (see the PR description).
"""

import random
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.errors import ErrorCode
from app.core.time import now_ist
from app.models.booking import Booking
from app.models.sport import Sport, Venue
from app.models.user import User
from app.repositories import sports as sports_repo
from app.repositories import users as users_repo
from tests.concurrency.harness import Race, assert_invariants, at, confirmed_spots, tally
from tests.conftest import CommittedDb
from tests.factories import make_booking, make_settings, make_student, make_venue

pytestmark = [pytest.mark.db, pytest.mark.slow, pytest.mark.concurrency]

ATTEMPTS = range(5)
SOAK_WAVES = 4
SOAK_WAVE_SIZE = 50
ALLOWED_SOAK_OUTCOMES = {
    (201, None),
    (409, ErrorCode.SLOT_FULL),
    (409, ErrorCode.ALREADY_BOOKED_THIS_SLOT),
    (409, ErrorCode.QUOTA_EXCEEDED),
}


async def test_direct_inserts_hit_the_named_unique_indexes(committed_db: CommittedDb) -> None:
    async with committed_db.session() as setup:
        court = await make_venue(setup, capacity=4)
        first, second = await make_student(setup), await make_student(setup)
        await make_booking(setup, first, court, at(10), spot_no=1)
        await setup.commit()

    async with committed_db.session() as session:
        with pytest.raises(IntegrityError, match="uq_bookings_venue_start_user"):
            await make_booking(session, first, court, at(10), spot_no=2)
    async with committed_db.session() as session:
        with pytest.raises(IntegrityError, match="uq_bookings_venue_start_spot"):
            await make_booking(session, second, court, at(10), spot_no=1)


def _without_locks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make book_spot read users, sports and venues without taking any row lock."""

    async def plain_venue(session: AsyncSession, venue_id: int) -> Venue | None:
        return await session.get(Venue, venue_id, populate_existing=True)

    async def plain_sport(session: AsyncSession, sport_id: int) -> Sport | None:
        return await session.get(Sport, sport_id, populate_existing=True)

    async def plain_user(session: AsyncSession, user_id: Any) -> User | None:
        return await session.get(User, user_id, populate_existing=True)

    monkeypatch.setattr(sports_repo, "lock_venue", plain_venue)
    monkeypatch.setattr(sports_repo, "lock_sport_shared", plain_sport)
    monkeypatch.setattr(users_repo, "get_for_update", plain_user)


@pytest.mark.parametrize("attempt", ATTEMPTS)
async def test_unique_indexes_map_to_409_when_the_locks_are_gone(
    race: Race,
    committed_db: CommittedDb,
    migrated_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    attempt: int,
) -> None:
    """Without any lock only the indexes decide; they must give 409, never 500."""
    async with committed_db.session() as setup:
        # A quota of 1 would let a request that passed the one-spot check (step 6) before the
        # winner committed be refused by the quota check (step 7) after it: a QUOTA_EXCEEDED
        # that says nothing about the indexes. With room in the quota only they decide.
        await make_settings(setup, default_daily_quota=5)
        court = await make_venue(setup, capacity=4)
        students = [await make_student(setup) for _ in range(10)]
        same_student = await make_student(setup)
        other_court = await make_venue(setup, capacity=4)
        await setup.commit()
    _without_locks(monkeypatch)

    # Different students racing for spots: the spot index settles it.
    responses = await race.fire([(s, court.id, at(10)) for s in students])
    counts = tally(responses)
    assert set(counts) <= {(201, None), (409, ErrorCode.SLOT_FULL)}, counts
    assert 1 <= counts[(201, None)] <= 4
    assert len(await confirmed_spots(migrated_engine, court.id, at(10))) == counts[(201, None)]

    # One student racing against themselves: exactly one row can ever be CONFIRMED.
    responses = await race.fire([(same_student, other_court.id, at(10)) for _ in range(5)])
    counts = tally(responses)
    assert set(counts) <= {
        (201, None),
        (409, ErrorCode.ALREADY_BOOKED_THIS_SLOT),
        (409, ErrorCode.SLOT_FULL),
    }, counts
    assert counts[(201, None)] == 1
    await assert_invariants(migrated_engine, now=now_ist())


@pytest.mark.parametrize("attempt", range(2))
async def test_soak_has_no_deadlock_and_keeps_the_invariants(
    race: Race,
    committed_db: CommittedDb,
    migrated_engine: AsyncEngine,
    backstop_hits: list[str],
    attempt: int,
) -> None:
    rng = random.Random(59 + attempt)  # noqa: S311 - seeded: the same operations on every run
    async with committed_db.session() as setup:
        await make_settings(setup, default_daily_quota=20)
        courts = [await make_venue(setup, capacity=2) for _ in range(3)]
        students = [await make_student(setup) for _ in range(12)]
        await setup.commit()

    created = 0
    for _ in range(SOAK_WAVES):
        wave = [
            (rng.choice(students), rng.choice(courts).id, at(rng.randint(9, 13)))
            for _ in range(SOAK_WAVE_SIZE)
        ]
        counts = tally(await race.fire(wave))
        # A deadlock would surface as a 5xx (40P01) and a bug as a status outside this set.
        assert set(counts) <= ALLOWED_SOAK_OUTCOMES, counts
        created += counts[(201, None)]
        await assert_invariants(migrated_engine, now=now_ist())

    assert created > 0
    assert backstop_hits == []  # every conflict was settled under the locks
    async with committed_db.session() as check:
        total = (await check.execute(select(func.count()).select_from(Booking))).scalar_one()
    assert total == created
