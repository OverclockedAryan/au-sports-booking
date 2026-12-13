"""Queries on ``admin_blocks``: reads only, no business rules, no commits."""

import uuid
from collections.abc import Collection
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin_block import AdminBlock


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
