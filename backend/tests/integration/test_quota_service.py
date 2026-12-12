"""``app.services.quota`` against PostgreSQL: the async loaders POST /bookings (#51) will use."""

from datetime import datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST
from app.models.enums import BookingStatus, QuotaScope, Role
from app.services.quota import load_day_usage, quota_blocker
from tests.factories import (
    make_booking,
    make_settings,
    make_sport,
    make_staff,
    make_student,
    make_venue,
)

pytestmark = pytest.mark.db

DAY = datetime(2026, 12, 14, tzinfo=IST).date()


def at(h: int, day: int = 14) -> datetime:
    return datetime(2026, 12, day, h, tzinfo=IST)


async def test_load_day_usage_returns_only_the_users_quota_bookings_of_that_day(
    db_session: AsyncSession,
) -> None:
    sport = await make_sport(db_session)
    first = await make_venue(db_session, sport, capacity=4)
    second = await make_venue(db_session, sport, capacity=4)
    me = await make_student(db_session)
    other = await make_student(db_session)
    confirmed = await make_booking(db_session, me, first, at(9))
    no_show = await make_booking(db_session, me, second, at(10), status=BookingStatus.NO_SHOW)
    for status in (BookingStatus.CANCELLED_BY_USER, BookingStatus.CANCELLED_BY_ADMIN):
        await make_booking(db_session, me, first, at(11), status=status)
    await make_booking(db_session, me, first, at(9, day=15))
    await make_booking(db_session, me, first, at(9, day=13))
    await make_booking(db_session, other, first, at(12))

    usage = await load_day_usage(db_session, me, DAY)

    assert [b.id for b in usage] == [confirmed.id, no_show.id]
    assert {b.user_id for b in usage} == {me.id}
    assert [(b.venue_id, b.sport_id) for b in usage] == [
        (first.id, sport.id),
        (second.id, sport.id),
    ]


async def test_quota_blocker_loads_the_day_and_applies_the_rules(
    db_session: AsyncSession,
) -> None:
    settings = await make_settings(
        db_session, quota_scope=QuotaScope.PER_SPORT, default_daily_quota=1, max_courts_per_day=1
    )
    sport = await make_sport(db_session)
    roomy = await make_sport(db_session, daily_quota_override=3)
    first = await make_venue(db_session, sport)
    second = await make_venue(db_session, sport)
    roomy_court = await make_venue(db_session, roomy)
    me = await make_student(db_session)
    await make_booking(db_session, me, first, at(9))

    assert await quota_blocker(db_session, settings, me, second, sport, DAY) == "daily"
    assert await quota_blocker(db_session, settings, me, roomy_court, roomy, DAY) == "max_courts"
    tomorrow = DAY.replace(day=15)
    assert await quota_blocker(db_session, settings, me, second, sport, tomorrow) is None
    staff = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    assert await quota_blocker(db_session, settings, staff, second, sport, DAY) is None
