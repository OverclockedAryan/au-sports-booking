"""sports table: name uniqueness, override checks, venue ordering and delete protection (#14)."""

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.errors import constraint_name
from app.models import Sport, Venue
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db


async def test_defaults(db_session: AsyncSession) -> None:
    await db_session.execute(text("INSERT INTO sports (name) VALUES ('Tennis')"))

    sport = (await db_session.execute(select(Sport))).scalar_one()
    assert sport.is_active is True
    assert sport.daily_quota_override is None
    assert sport.slot_duration_override is None


async def test_duplicate_name_is_rejected(db_session: AsyncSession) -> None:
    db_session.add(Sport(name="Badminton"))
    await db_session.commit()

    async with expect_violation(db_session, "uq_sports_name"):
        db_session.add(Sport(name="Badminton"))


@pytest.mark.parametrize("quota", [None, 1, 3])
async def test_daily_quota_override_accepts_null_or_positive(
    db_session: AsyncSession, quota: int | None
) -> None:
    db_session.add(Sport(name="Badminton", daily_quota_override=quota))
    await db_session.flush()


@pytest.mark.parametrize("quota", [0, -1])
async def test_daily_quota_override_below_one_is_rejected(
    db_session: AsyncSession, quota: int
) -> None:
    async with expect_violation(db_session, "ck_sports_daily_quota_override_positive"):
        db_session.add(Sport(name="Badminton", daily_quota_override=quota))


@pytest.mark.parametrize("minutes", [None, 30, 60])
async def test_slot_duration_override_accepts_null_or_positive(
    db_session: AsyncSession, minutes: int | None
) -> None:
    db_session.add(Sport(name="Badminton", slot_duration_override=minutes))
    await db_session.flush()


async def test_slot_duration_override_zero_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_sports_slot_duration_override_positive"):
        db_session.add(Sport(name="Badminton", slot_duration_override=0))


async def test_venues_are_ordered_by_name(db_session: AsyncSession) -> None:
    sport = Sport(name="Badminton")
    db_session.add(sport)
    await db_session.flush()
    db_session.add_all(
        [Venue(sport_id=sport.id, name=name) for name in ("Court 3", "Court 1", "Court 2")]
    )
    await db_session.commit()
    db_session.expunge_all()

    loaded = (
        await db_session.execute(select(Sport).options(selectinload(Sport.venues)))
    ).scalar_one()
    assert [venue.name for venue in loaded.venues] == ["Court 1", "Court 2", "Court 3"]


async def test_venue_sport_relationship(db_session: AsyncSession) -> None:
    sport = Sport(name="Table Tennis")
    db_session.add(sport)
    await db_session.flush()
    db_session.add(Venue(sport_id=sport.id, name="Table 1", capacity=2))
    await db_session.commit()
    db_session.expunge_all()

    venue = (
        await db_session.execute(select(Venue).options(selectinload(Venue.sport)))
    ).scalar_one()
    assert venue.sport.name == "Table Tennis"


async def test_deleting_a_sport_with_venues_is_rejected(db_session: AsyncSession) -> None:
    sport = Sport(name="Badminton")
    db_session.add(sport)
    await db_session.flush()
    db_session.add(Venue(sport_id=sport.id, name="Court 1"))
    await db_session.commit()

    async with expect_violation(db_session, "fk_venues_sport_id_sports"):
        await db_session.delete(sport)


async def test_raw_delete_of_a_sport_with_venues_is_rejected(db_session: AsyncSession) -> None:
    sport_id = (
        await db_session.execute(text("INSERT INTO sports (name) VALUES ('Tennis') RETURNING id"))
    ).scalar_one()
    await db_session.execute(
        text("INSERT INTO venues (sport_id, name) VALUES (:sport_id, 'Court 1')"),
        {"sport_id": sport_id},
    )

    with pytest.raises(IntegrityError) as excinfo:
        await db_session.execute(text("DELETE FROM sports WHERE id = :id"), {"id": sport_id})
    assert constraint_name(excinfo.value) == "fk_venues_sport_id_sports"
    await db_session.rollback()


async def test_deleting_a_sport_without_venues_is_allowed(db_session: AsyncSession) -> None:
    sport = Sport(name="Hockey")
    db_session.add(sport)
    await db_session.commit()

    await db_session.delete(sport)
    await db_session.flush()

    assert (await db_session.execute(select(Sport))).scalars().all() == []
