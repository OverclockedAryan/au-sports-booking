"""Queries on ``admin_blocks``: reads only, no business rules, no commits."""

import uuid
from collections.abc import Collection
from datetime import date, datetime
from typing import NamedTuple

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin_block import AdminBlock
from app.models.booking import Booking
from app.models.enums import BookingStatus
from app.models.sport import Sport, Venue


def _require_aware(*values: datetime) -> None:
    """Reject naive datetimes: their meaning would depend on the server's local time zone."""
    for value in values:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Block times must be timezone-aware datetimes.")


async def find_overlapping(
    session: AsyncSession,
    venue_ids: Collection[int],
    start: datetime,
    end: datetime,
    *,
    exclude_ids: Collection[uuid.UUID] = (),
) -> list[AdminBlock]:
    """Blocks on ``venue_ids`` that overlap the half-open range ``[start, end)``.

    Touching ranges do not overlap: a block ending at 17:00 does not cover a slot starting at
    17:00. ``exclude_ids`` leaves out blocks by id, e.g. the block or series being edited.
    Ordered by court, then start time. Raises ``ValueError`` unless ``start < end``: an empty
    range overlaps nothing (as in ``ex_admin_blocks_no_overlap``), and a reversed one is a bug.
    """
    _require_aware(start, end)
    if start >= end:
        raise ValueError("start must be before end.")
    stmt = (
        select(AdminBlock)
        .where(
            AdminBlock.venue_id.in_(list(venue_ids)),
            AdminBlock.start_time < end,
            AdminBlock.end_time > start,
        )
        .order_by(AdminBlock.venue_id, AdminBlock.start_time)
    )
    if exclude_ids:
        stmt = stmt.where(AdminBlock.id.not_in(list(exclude_ids)))
    return list((await session.scalars(stmt)).all())


async def list_for_day(
    session: AsyncSession,
    venue_ids: Collection[int],
    block_date: date,
) -> list[AdminBlock]:
    """Blocks on ``venue_ids`` for one IST ``block_date``, ordered by court, then start time."""
    stmt = (
        select(AdminBlock)
        .where(
            AdminBlock.venue_id.in_(list(venue_ids)),
            AdminBlock.block_date == block_date,
        )
        .order_by(AdminBlock.venue_id, AdminBlock.start_time)
    )
    return list((await session.scalars(stmt)).all())


async def list_series(session: AsyncSession, recurrence_group_id: uuid.UUID) -> list[AdminBlock]:
    """Every row of one recurring series, ordered by ``block_date``, court, then start time."""
    stmt = (
        select(AdminBlock)
        .where(AdminBlock.recurrence_group_id == recurrence_group_id)
        .order_by(AdminBlock.block_date, AdminBlock.venue_id, AdminBlock.start_time)
    )
    return list((await session.scalars(stmt)).all())


class UpcomingBlock(NamedTuple):
    """One ``admin_blocks`` row with its court and sport names, for the staff Home (#62)."""

    id: uuid.UUID
    recurrence_group_id: uuid.UUID | None
    block_date: date
    start_time: datetime
    end_time: datetime
    reason: str
    venue_id: int
    venue_name: str
    sport_name: str


async def list_upcoming_with_courts(
    session: AsyncSession, *, now: datetime, horizon: datetime
) -> list[UpcomingBlock]:
    """Blocks that have not ended at ``now`` (``end_time > now``) and start before ``horizon``.

    Every court and sport, open or closed. Ordered by start, end and reason (so the rows of one
    multi-court block are next to each other), then sport name, court name and court id.
    """
    _require_aware(now, horizon)
    stmt = (
        select(
            AdminBlock.id,
            AdminBlock.recurrence_group_id,
            AdminBlock.block_date,
            AdminBlock.start_time,
            AdminBlock.end_time,
            AdminBlock.reason,
            Venue.id,
            Venue.name,
            Sport.name,
        )
        .join(Venue, Venue.id == AdminBlock.venue_id)
        .join(Sport, Sport.id == Venue.sport_id)
        .where(AdminBlock.end_time > now, AdminBlock.start_time < horizon)
        .order_by(
            AdminBlock.start_time,
            AdminBlock.end_time,
            AdminBlock.reason,
            Sport.name,
            Venue.name,
            Venue.id,
        )
    )
    return [UpcomingBlock(*row) for row in await session.execute(stmt)]


async def cancelled_students_by_block(
    session: AsyncSession, block_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, frozenset[uuid.UUID]]:
    """For each block, the students whose bookings it cancelled (and so emailed): one query.

    A booking counts when it is ``CANCELLED_BY_ADMIN`` on the block's court, overlaps the block
    and its ``cancellation_reason`` equals the block's ``reason`` (block preemption stores the
    block's reason there, database.md ``bookings``; #58's ``students_notified_by_block``).
    Nothing links a booking to the block that cancelled it, so a staff cancellation with the same
    reason text on that court and time also counts, and editing a block's reason or times
    afterwards loses its earlier cancellations. Blocks with none map to an empty set.
    """
    ids = list(block_ids)
    if not ids:
        return {}
    found: dict[uuid.UUID, set[uuid.UUID]] = {block_id: set() for block_id in ids}
    stmt = (
        select(AdminBlock.id, Booking.user_id)
        .join(
            Booking,
            and_(
                Booking.venue_id == AdminBlock.venue_id,
                Booking.status == BookingStatus.CANCELLED_BY_ADMIN,
                Booking.cancellation_reason == AdminBlock.reason,
                Booking.start_time < AdminBlock.end_time,
                Booking.end_time > AdminBlock.start_time,
            ),
        )
        .where(AdminBlock.id.in_(ids))
        .distinct()
    )
    for block_id, user_id in await session.execute(stmt):
        found[block_id].add(user_id)
    return {block_id: frozenset(users) for block_id, users in found.items()}
