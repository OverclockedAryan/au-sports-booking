"""Booking queries for the booking engine (M4): queries only, no business rules, no commits.

Capacity is counted over ``CONFIRMED`` bookings that overlap the requested ``[start, end)``
(half-open: ``start_time < end AND end_time > start``). When slots line up this equals "same
``start_time``"; it also catches bookings kept from before a mid-day change of opening hours or
slot length (ADR-008). Callers hold the venue row lock while they count and pick a spot.
"""

from datetime import datetime

from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking import Booking
from app.models.enums import BookingStatus


def _confirmed_overlapping(venue_id: int, start: datetime, end: datetime) -> ColumnElement[bool]:
    """``CONFIRMED`` bookings on ``venue_id`` overlapping ``[start, end)``; aware datetimes only."""
    for value in (start, end):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("start and end must be timezone-aware datetimes.")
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


def lowest_free_spot(taken: set[int], capacity: int) -> int | None:
    """Lowest spot number in ``1..capacity`` not in ``taken``; ``None`` when every spot is taken.

    Numbers above ``capacity`` (kept after a capacity cut) are ignored.
    """
    return next((spot for spot in range(1, capacity + 1) if spot not in taken), None)
