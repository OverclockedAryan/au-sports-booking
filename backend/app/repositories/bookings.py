"""Booking queries for the booking engine (M4): queries only, no business rules, no commits.

Capacity is counted over ``CONFIRMED`` bookings that overlap the requested ``[start, end)``
(half-open: ``start_time < end AND end_time > start``). When slots line up this equals "same
``start_time``"; it also catches bookings kept from before a mid-day change of opening hours or
slot length (ADR-008). Callers hold the venue row lock while they count and pick a spot.
"""

import uuid
from collections.abc import Collection
from datetime import date, datetime
from typing import NamedTuple

from sqlalchemy import ColumnElement, and_, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.booking import Booking
from app.models.enums import BookingStatus


def _confirmed_overlapping(venue_id: int, start: datetime, end: datetime) -> ColumnElement[bool]:
    """``CONFIRMED`` bookings on ``venue_id`` overlapping ``[start, end)``.

    Aware datetimes and ``start < end`` only: an empty range overlaps nothing, but the plain
    comparison would match every booking around that instant.
    """
    for value in (start, end):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("start and end must be timezone-aware datetimes.")
    if start >= end:
        raise ValueError("start must be before end.")
    return and_(
        Booking.venue_id == venue_id,
        Booking.status == BookingStatus.CONFIRMED,
        Booking.start_time < end,
        Booking.end_time > start,
    )


async def count_confirmed_overlapping(
    session: AsyncSession, venue_id: int, start: datetime, end: datetime
) -> int:
    """Number of ``CONFIRMED`` bookings (spots taken) on the court overlapping ``[start, end)``."""
    stmt = (
        select(func.count())
        .select_from(Booking)
        .where(_confirmed_overlapping(venue_id, start, end))
    )
    return (await session.execute(stmt)).scalar_one()


async def taken_spot_numbers(
    session: AsyncSession, venue_id: int, start: datetime, end: datetime
) -> set[int]:
    """``spot_no`` of each ``CONFIRMED`` booking on the court overlapping ``[start, end)``."""
    stmt = select(Booking.spot_no).where(_confirmed_overlapping(venue_id, start, end))
    return set((await session.scalars(stmt)).all())


async def user_has_confirmed_overlapping(
    session: AsyncSession, user_id: uuid.UUID, venue_id: int, start: datetime, end: datetime
) -> bool:
    """Whether the user has a ``CONFIRMED`` spot on the court overlapping ``[start, end)``."""
    stmt = select(
        select(Booking.id)
        .where(_confirmed_overlapping(venue_id, start, end), Booking.user_id == user_id)
        .exists()
    )
    return bool((await session.execute(stmt)).scalar_one())


async def count_confirmed_not_ended_by_date(
    session: AsyncSession, now: datetime
) -> dict[date, int]:
    """``CONFIRMED`` bookings on every court whose ``end_time`` is after ``now``, per IST date.

    For the Booking rules warning that bookings keep their times when the hours change (#69).
    Dates with none are left out, so ``{}`` means no booking is still to come or running.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime.")
    stmt = (
        select(Booking.booking_date, func.count())
        .where(Booking.status == BookingStatus.CONFIRMED, Booking.end_time > now)
        .group_by(Booking.booking_date)
    )
    return {booking_date: count for booking_date, count in await session.execute(stmt)}


async def add_booking(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    venue_id: int,
    sport_id: int,
    booking_date: date,
    start: datetime,
    end: datetime,
    spot_no: int,
    created_at: datetime,
) -> Booking:
    """Insert a ``CONFIRMED`` booking and flush; never commits.

    A flush that hits ``uq_bookings_venue_start_user`` or ``uq_bookings_venue_start_spot`` raises
    ``IntegrityError`` for the service to map (``app.db.errors.map_integrity_error``).
    """
    booking = Booking(
        user_id=user_id,
        venue_id=venue_id,
        sport_id=sport_id,
        booking_date=booking_date,
        start_time=start,
        end_time=end,
        spot_no=spot_no,
        status=BookingStatus.CONFIRMED,
        created_at=created_at,
    )
    session.add(booking)
    await session.flush()
    return booking


def lowest_free_spot(taken: set[int], capacity: int) -> int | None:
    """Lowest spot number in ``1..capacity`` not in ``taken``; ``None`` when every spot is taken.

    Numbers above ``capacity`` (kept after a capacity cut) are ignored.
    """
    return next((spot for spot in range(1, capacity + 1) if spot not in taken), None)


class DayBooking(NamedTuple):
    """The few columns the slot grid reads from a booking; never a user's profile."""

    id: uuid.UUID
    user_id: uuid.UUID
    venue_id: int
    sport_id: int
    start_time: datetime
    end_time: datetime
    status: BookingStatus


async def list_confirmed_for_venues_on_day(
    session: AsyncSession, venue_ids: Collection[int], booking_date: date
) -> list[DayBooking]:
    """``CONFIRMED`` bookings on the courts for one IST date (``idx_bookings_venue_date``).

    Ordered by start time, then id. For counting spots and finding the caller's own booking.
    """
    stmt = (
        select(
            Booking.id,
            Booking.user_id,
            Booking.venue_id,
            Booking.sport_id,
            Booking.start_time,
            Booking.end_time,
            Booking.status,
        )
        .where(
            Booking.venue_id.in_(list(venue_ids)),
            Booking.booking_date == booking_date,
            Booking.status == BookingStatus.CONFIRMED,
        )
        .order_by(Booking.start_time, Booking.id)
    )
    return [DayBooking(*row) for row in await session.execute(stmt)]


async def list_quota_bookings_for_user_on_day(
    session: AsyncSession, user_id: uuid.UUID, booking_date: date
) -> list[DayBooking]:
    """The user's ``CONFIRMED`` and ``NO_SHOW`` bookings (the ones that use quota) on one date.

    Uses ``idx_bookings_user_date_sport``. Cancelled bookings are not returned.
    """
    stmt = (
        select(
            Booking.id,
            Booking.user_id,
            Booking.venue_id,
            Booking.sport_id,
            Booking.start_time,
            Booking.end_time,
            Booking.status,
        )
        .where(
            Booking.user_id == user_id,
            Booking.booking_date == booking_date,
            Booking.status.in_((BookingStatus.CONFIRMED, BookingStatus.NO_SHOW)),
        )
        .order_by(Booking.start_time, Booking.id)
    )
    return [DayBooking(*row) for row in await session.execute(stmt)]


async def lock_confirmed_for_user_ending_after(
    session: AsyncSession, user_id: uuid.UUID, after: datetime
) -> list[Booking]:
    """The user's ``CONFIRMED`` bookings with ``end_time > after``, locked ``FOR UPDATE``.

    In ascending ``id`` order (booking-engine.md §4 lock order), with the court and sport loaded
    for the cancellation email. The status is re-read under the lock (``populate_existing``), so a
    booking a concurrent self-cancel or staff action just changed is not returned.
    """
    stmt = (
        select(Booking)
        .where(
            Booking.user_id == user_id,
            Booking.status == BookingStatus.CONFIRMED,
            Booking.end_time > after,
        )
        .order_by(Booking.id)
        .with_for_update()
        .options(selectinload(Booking.venue), selectinload(Booking.sport))
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(stmt)).all())


class HomeBookingCounts(NamedTuple):
    """The booking numbers of the staff Home ``today`` card (#62); counts only, never who."""

    bookings_today: int
    bookings_same_weekday_last_week: int
    players_on_court_now: int
    courts_in_use_now: int
    no_shows_today: int
    cancellations_today: int


_USES_QUOTA = (BookingStatus.CONFIRMED, BookingStatus.NO_SHOW)
_CANCELLED = (BookingStatus.CANCELLED_BY_USER, BookingStatus.CANCELLED_BY_ADMIN)


async def home_booking_counts(
    session: AsyncSession, *, today: date, last_week: date, now: datetime
) -> HomeBookingCounts:
    """Every booking number of the staff Home in one aggregate query over two dates.

    By ``booking_date``: ``CONFIRMED`` + ``NO_SHOW`` on ``today`` and on ``last_week``,
    ``NO_SHOW`` on ``today``, and ``CANCELLED_BY_USER`` + ``CANCELLED_BY_ADMIN`` on ``today``.
    In progress at ``now``: ``CONFIRMED`` bookings with ``start_time <= now < end_time`` and the
    number of distinct courts they are on. ``now`` must fall on ``today`` (IST): a booking never
    crosses midnight, so every booking in progress then is dated ``today``.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be a timezone-aware datetime.")
    on_today = Booking.booking_date == today
    in_progress = and_(
        Booking.status == BookingStatus.CONFIRMED,
        Booking.start_time <= now,
        Booking.end_time > now,
    )
    stmt = select(
        func.count().filter(on_today, Booking.status.in_(_USES_QUOTA)),
        func.count().filter(Booking.booking_date == last_week, Booking.status.in_(_USES_QUOTA)),
        func.count().filter(in_progress),
        func.count(distinct(Booking.venue_id)).filter(in_progress),
        func.count().filter(on_today, Booking.status == BookingStatus.NO_SHOW),
        func.count().filter(on_today, Booking.status.in_(_CANCELLED)),
    ).where(Booking.booking_date.in_((today, last_week)))
    return HomeBookingCounts(*(await session.execute(stmt)).one())
