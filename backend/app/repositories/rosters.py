"""Reads behind the staff roster and the Today board (#55, #63): queries only, no commits.

Staff-only data: these rows carry players' names and emails, so they are never handed to a
student-facing endpoint and never logged. Plain reads, no row locks.
"""

import uuid
from collections.abc import Collection
from datetime import date, datetime
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.booking import Booking
from app.models.enums import BookingStatus
from app.models.program import Program
from app.models.sport import Sport, Venue
from app.models.user import User

ROSTER_STATUSES = (BookingStatus.CONFIRMED, BookingStatus.NO_SHOW)
"""The bookings a roster lists; cancelled ones are only in History."""


class RosterCourt(NamedTuple):
    """A court, active or not, with the sport fields the roster and slot generator need."""

    venue_id: int
    venue_name: str
    capacity: int
    sport_id: int
    sport_name: str
    slot_duration_override: int | None


class RosterBooking(NamedTuple):
    """One ``CONFIRMED`` or ``NO_SHOW`` booking with its player and the no-show marker's name."""

    booking_id: uuid.UUID
    venue_id: int
    user_id: uuid.UUID
    start_time: datetime
    end_time: datetime
    spot_no: int
    status: BookingStatus
    no_show_at: datetime | None
    created_at: datetime
    full_name: str | None
    email: str
    admission_year: int | None
    program_id: int | None
    program_name: str | None
    no_show_by_name: str | None


async def list_courts(session: AsyncSession, venue_ids: Collection[int]) -> list[RosterCourt]:
    """The courts with these ids, active or not, with their sport; one query, ordered by id.

    Unknown ids are left out.
    """
    stmt = (
        select(
            Venue.id,
            Venue.name,
            Venue.capacity,
            Sport.id,
            Sport.name,
            Sport.slot_duration_override,
        )
        .join(Sport, Sport.id == Venue.sport_id)
        .where(Venue.id.in_(list(venue_ids)))
        .order_by(Venue.id)
    )
    return [RosterCourt(*row) for row in await session.execute(stmt)]


async def list_roster_bookings(
    session: AsyncSession, venue_ids: Collection[int], booking_date: date
) -> list[RosterBooking]:
    """``CONFIRMED`` and ``NO_SHOW`` bookings on the courts for one IST date, in one query.

    Joined with the player (name, email, admission year), the player's programme (outer join: it
    may be unset) and the staff member in ``no_show_by`` (outer join). Uses
    ``idx_bookings_venue_date``. Ordered by court, start time, then booking id.
    """
    marker = aliased(User, name="no_show_marker")
    stmt = (
        select(
            Booking.id,
            Booking.venue_id,
            Booking.user_id,
            Booking.start_time,
            Booking.end_time,
            Booking.spot_no,
            Booking.status,
            Booking.no_show_at,
            Booking.created_at,
            User.full_name,
            User.email,
            User.admission_year,
            Program.id,
            Program.name,
            marker.full_name,
        )
        .join(User, User.id == Booking.user_id)
        .outerjoin(Program, Program.id == User.program_id)
        .outerjoin(marker, marker.id == Booking.no_show_by)
        .where(
            Booking.venue_id.in_(list(venue_ids)),
            Booking.booking_date == booking_date,
            Booking.status.in_(ROSTER_STATUSES),
        )
        .order_by(Booking.venue_id, Booking.start_time, Booking.id)
    )
    # _make: a 15-column select is past the arity SQLAlchemy's Row types spell out.
    return [RosterBooking._make(row) for row in await session.execute(stmt)]
