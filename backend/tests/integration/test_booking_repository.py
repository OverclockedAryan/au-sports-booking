"""Booking repository queries against PostgreSQL: the half-open overlap count (#15)."""

from datetime import datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST, now_utc, to_ist
from app.models import Booking, Sport, User, Venue
from app.models.enums import BookingStatus
from app.repositories.bookings import (
    count_confirmed_overlapping,
    lowest_free_spot,
    taken_spot_numbers,
)

pytestmark = pytest.mark.db

# The slot being booked: 17:00-18:00 IST.
SLOT_START = datetime(2026, 12, 14, 17, 0, tzinfo=IST)
SLOT_END = SLOT_START + timedelta(hours=1)


async def _setup(
    session: AsyncSession, *, students: int, courts: int = 1
) -> tuple[list[User], list[Venue]]:
    sport = Sport(name="Badminton")
    session.add(sport)
    await session.flush()
    venues = [Venue(sport_id=sport.id, name=f"Court {n}", capacity=4) for n in range(1, courts + 1)]
    users = [User(email=f"student{n}@ahduni.edu.in") for n in range(1, students + 1)]
    session.add_all([*venues, *users])
    await session.flush()
    return users, venues


def _booking(
    user: User,
    venue: Venue,
    start: datetime,
    end: datetime,
    *,
    spot_no: int = 1,
    status: BookingStatus = BookingStatus.CONFIRMED,
) -> Booking:
    return Booking(
        user_id=user.id,
        venue_id=venue.id,
        sport_id=venue.sport_id,
        booking_date=to_ist(start).date(),
        start_time=start,
        end_time=end,
        spot_no=spot_no,
        status=status,
        cancellation_reason="Practice" if status is BookingStatus.CANCELLED_BY_ADMIN else None,
        no_show_at=now_utc() if status is BookingStatus.NO_SHOW else None,
    )


def _at(hour: int, minute: int = 0) -> datetime:
    return SLOT_START.replace(hour=hour, minute=minute)


async def _taken(session: AsyncSession, venue: Venue) -> tuple[int, set[int]]:
    count = await count_confirmed_overlapping(session, venue.id, SLOT_START, SLOT_END)
    spots = await taken_spot_numbers(session, venue.id, SLOT_START, SLOT_END)
    return count, spots


async def test_kept_booking_overlapping_the_slot_is_counted(db_session: AsyncSession) -> None:
    """A 17:30-18:30 booking kept from before a mid-day change of slot times still takes a spot."""
    (student,), (court,) = await _setup(db_session, students=1)
    db_session.add(_booking(student, court, _at(17, 30), _at(18, 30), spot_no=1))
    await db_session.flush()

    assert await _taken(db_session, court) == (1, {1})


async def test_touching_bookings_are_not_counted(db_session: AsyncSession) -> None:
    (before, after), (court,) = await _setup(db_session, students=2)
    db_session.add_all(
        [
            _booking(before, court, _at(16), _at(17), spot_no=1),
            _booking(after, court, _at(18), _at(19), spot_no=2),
        ]
    )
    await db_session.flush()

    assert await _taken(db_session, court) == (0, set())


async def test_bookings_that_are_not_confirmed_are_not_counted(db_session: AsyncSession) -> None:
    students, (court,) = await _setup(db_session, students=4)
    statuses = [
        BookingStatus.CANCELLED_BY_USER,
        BookingStatus.CANCELLED_BY_ADMIN,
        BookingStatus.NO_SHOW,
        BookingStatus.CONFIRMED,
    ]
    db_session.add_all(
        [
            _booking(student, court, SLOT_START, SLOT_END, spot_no=n, status=status)
            for n, (student, status) in enumerate(zip(students, statuses, strict=True), start=1)
        ]
    )
    await db_session.flush()

    assert await _taken(db_session, court) == (1, {4})


async def test_other_courts_are_not_counted(db_session: AsyncSession) -> None:
    (student,), (court_1, court_2) = await _setup(db_session, students=1, courts=2)
    db_session.add(_booking(student, court_2, SLOT_START, SLOT_END, spot_no=1))
    await db_session.flush()

    assert await _taken(db_session, court_1) == (0, set())
    assert await _taken(db_session, court_2) == (1, {1})


async def test_picking_the_next_spot(db_session: AsyncSession) -> None:
    """Spots 1 and 3 taken (one by a kept 17:30 booking) -> spot 2 is next, then 4, then full."""
    students, (court,) = await _setup(db_session, students=4)
    db_session.add_all(
        [
            _booking(students[0], court, SLOT_START, SLOT_END, spot_no=1),
            _booking(students[1], court, _at(17, 30), _at(18, 30), spot_no=3),
        ]
    )
    await db_session.flush()

    count, taken = await _taken(db_session, court)
    assert (count, taken) == (2, {1, 3})
    assert lowest_free_spot(taken, court.capacity) == 2

    db_session.add_all(
        [
            _booking(students[2], court, SLOT_START, SLOT_END, spot_no=2),
            _booking(students[3], court, SLOT_START, SLOT_END, spot_no=4),
        ]
    )
    await db_session.flush()

    count, taken = await _taken(db_session, court)
    assert (count, taken) == (4, {1, 2, 3, 4})
    assert lowest_free_spot(taken, court.capacity) is None
