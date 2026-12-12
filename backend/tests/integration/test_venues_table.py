"""venues table ("courts"): capacity check and default, per-sport name uniqueness (#14)."""

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Sport, Venue
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db


async def _sport(session: AsyncSession, name: str = "Badminton") -> Sport:
    sport = Sport(name=name)
    session.add(sport)
    await session.commit()
    return sport


async def test_capacity_zero_is_rejected(db_session: AsyncSession) -> None:
    sport = await _sport(db_session)

    async with expect_violation(db_session, "ck_venues_capacity_min"):
        db_session.add(Venue(sport_id=sport.id, name="Court 1", capacity=0))


@pytest.mark.parametrize("capacity", [1, 2, 4])
async def test_positive_capacity_is_accepted(db_session: AsyncSession, capacity: int) -> None:
    sport = await _sport(db_session)
    db_session.add(Venue(sport_id=sport.id, name="Court 1", capacity=capacity))
    await db_session.flush()


async def test_venue_inserted_without_capacity_gets_one(db_session: AsyncSession) -> None:
    sport = await _sport(db_session)
    await db_session.execute(
        text("INSERT INTO venues (sport_id, name) VALUES (:sport_id, 'Court 1')"),
        {"sport_id": sport.id},
    )

    venue = (await db_session.execute(select(Venue))).scalar_one()
    assert venue.capacity == 1
    assert venue.is_whole_court is True
    assert venue.is_active is True


async def test_orm_venue_without_capacity_gets_one(db_session: AsyncSession) -> None:
    sport = await _sport(db_session)
    venue = Venue(sport_id=sport.id, name="Court 1")
    db_session.add(venue)
    await db_session.flush()

    assert venue.capacity == 1
    assert venue.is_active is True


async def test_same_court_name_under_two_sports_is_allowed(db_session: AsyncSession) -> None:
    badminton = await _sport(db_session, "Badminton")
    tennis = await _sport(db_session, "Tennis")
    db_session.add_all(
        [
            Venue(sport_id=badminton.id, name="Court 1"),
            Venue(sport_id=tennis.id, name="Court 1"),
        ]
    )
    await db_session.flush()


async def test_same_court_name_twice_under_one_sport_is_rejected(
    db_session: AsyncSession,
) -> None:
    sport = await _sport(db_session)
    db_session.add(Venue(sport_id=sport.id, name="Court 1"))
    await db_session.commit()

    async with expect_violation(db_session, "uq_venues_sport_id_name"):
        db_session.add(Venue(sport_id=sport.id, name="Court 1"))


async def test_unknown_sport_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "fk_venues_sport_id_sports"):
        db_session.add(Venue(sport_id=999_999, name="Court 1"))
