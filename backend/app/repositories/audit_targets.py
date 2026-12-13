"""Look up the current names behind Activity log targets (#71): reads only, no commits.

The Activity log resolves labels when it is read, from the rows the targets point at, so names
are never copied into the immutable ``audit_logs`` table (database.md, ADR-011). Each function
takes the ids of one target type found on a page and returns what it found; ids whose row no
longer exists are simply missing from the result.
"""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin_block import AdminBlock
from app.models.booking import Booking
from app.models.program import Program
from app.models.sport import Sport, Venue
from app.models.user import User

__all__ = [
    "BlockTarget",
    "BookingTarget",
    "CourtName",
    "SeriesTarget",
    "UserName",
    "block_targets",
    "booking_targets",
    "program_names",
    "series_targets",
    "sport_names",
    "user_names",
    "venue_names",
]


@dataclass(frozen=True, slots=True)
class UserName:
    full_name: str | None
    email: str | None


@dataclass(frozen=True, slots=True)
class CourtName:
    venue_name: str
    sport_name: str


@dataclass(frozen=True, slots=True)
class BookingTarget:
    student: UserName
    court: CourtName
    start_time: datetime
    end_time: datetime


@dataclass(frozen=True, slots=True)
class BlockTarget:
    court: CourtName
    start_time: datetime
    end_time: datetime


@dataclass(frozen=True, slots=True)
class SeriesTarget:
    """A recurring block series: its first court (by id), how many courts, and its date range."""

    court: CourtName
    court_count: int
    first_date: date
    last_date: date


async def user_names(
    session: AsyncSession, ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, UserName]:
    if not ids:
        return {}
    stmt = select(User.id, User.full_name, User.email).where(User.id.in_(ids))
    return {
        row.id: UserName(full_name=row.full_name, email=row.email)
        for row in (await session.execute(stmt)).all()
    }


async def booking_targets(
    session: AsyncSession, ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, BookingTarget]:
    if not ids:
        return {}
    stmt = (
        select(
            Booking.id,
            Booking.start_time,
            Booking.end_time,
            User.full_name,
            User.email,
            Venue.name.label("venue_name"),
            Sport.name.label("sport_name"),
        )
        .join(User, User.id == Booking.user_id)
        .join(Venue, Venue.id == Booking.venue_id)
        .join(Sport, Sport.id == Venue.sport_id)
        .where(Booking.id.in_(ids))
    )
    return {
        row.id: BookingTarget(
            student=UserName(full_name=row.full_name, email=row.email),
            court=CourtName(venue_name=row.venue_name, sport_name=row.sport_name),
            start_time=row.start_time,
            end_time=row.end_time,
        )
        for row in (await session.execute(stmt)).all()
    }


async def venue_names(session: AsyncSession, ids: Collection[int]) -> dict[int, CourtName]:
    if not ids:
        return {}
    stmt = (
        select(Venue.id, Venue.name, Sport.name.label("sport_name"))
        .join(Sport, Sport.id == Venue.sport_id)
        .where(Venue.id.in_(ids))
    )
    return {
        row.id: CourtName(venue_name=row.name, sport_name=row.sport_name)
        for row in (await session.execute(stmt)).all()
    }


async def sport_names(session: AsyncSession, ids: Collection[int]) -> dict[int, str]:
    if not ids:
        return {}
    stmt = select(Sport.id, Sport.name).where(Sport.id.in_(ids))
    return {row.id: row.name for row in (await session.execute(stmt)).all()}


async def program_names(session: AsyncSession, ids: Collection[int]) -> dict[int, str]:
    if not ids:
        return {}
    stmt = select(Program.id, Program.name).where(Program.id.in_(ids))
    return {row.id: row.name for row in (await session.execute(stmt)).all()}


async def block_targets(
    session: AsyncSession, ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, BlockTarget]:
    if not ids:
        return {}
    stmt = (
        select(
            AdminBlock.id,
            AdminBlock.start_time,
            AdminBlock.end_time,
            Venue.name.label("venue_name"),
            Sport.name.label("sport_name"),
        )
        .join(Venue, Venue.id == AdminBlock.venue_id)
        .join(Sport, Sport.id == Venue.sport_id)
        .where(AdminBlock.id.in_(ids))
    )
    return {
        row.id: BlockTarget(
            court=CourtName(venue_name=row.venue_name, sport_name=row.sport_name),
            start_time=row.start_time,
            end_time=row.end_time,
        )
        for row in (await session.execute(stmt)).all()
    }


async def series_targets(
    session: AsyncSession, group_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, SeriesTarget]:
    if not group_ids:
        return {}
    summary = (
        select(
            AdminBlock.recurrence_group_id.label("group_id"),
            func.min(AdminBlock.venue_id).label("venue_id"),
            func.count(func.distinct(AdminBlock.venue_id)).label("court_count"),
            func.min(AdminBlock.block_date).label("first_date"),
            func.max(AdminBlock.block_date).label("last_date"),
        )
        .where(AdminBlock.recurrence_group_id.in_(group_ids))
        .group_by(AdminBlock.recurrence_group_id)
        .subquery()
    )
    stmt = (
        select(
            summary,
            Venue.name.label("venue_name"),
            Sport.name.label("sport_name"),
        )
        .join(Venue, Venue.id == summary.c.venue_id)
        .join(Sport, Sport.id == Venue.sport_id)
    )
    return {
        row.group_id: SeriesTarget(
            court=CourtName(venue_name=row.venue_name, sport_name=row.sport_name),
            court_count=row.court_count,
            first_date=row.first_date,
            last_date=row.last_date,
        )
        for row in (await session.execute(stmt)).all()
    }
