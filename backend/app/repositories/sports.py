"""Queries on ``sports`` and ``venues``: reads only, no business rules, no commits.

Plain reads take no row locks. The booking transaction (#51) locks ``users`` -> ``sports`` ->
``venues`` in that order with ``lock_sport_shared`` and ``lock_venue``
(booking-engine.md section 3).
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.sport import Sport, Venue


async def get_active_sport(session: AsyncSession, sport_id: int) -> Sport | None:
    """The sport with this id if it is active, else ``None`` (unknown and inactive look alike)."""
    stmt = select(Sport).where(Sport.id == sport_id, Sport.is_active.is_(True))
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_active_venues(session: AsyncSession, sport_id: int) -> list[Venue]:
    """Active courts of one sport, ordered by name, then id."""
    stmt = (
        select(Venue)
        .where(Venue.sport_id == sport_id, Venue.is_active.is_(True))
        .order_by(Venue.name, Venue.id)
    )
    return list((await session.scalars(stmt)).all())


async def list_active_sports_with_venues(
    session: AsyncSession,
) -> list[tuple[Sport, list[Venue]]]:
    """Active sports ordered by name, each with its active courts (ordered by name, then id).

    One query; a sport with no active court is still listed, with an empty list.
    """
    stmt = (
        select(Sport, Venue)
        .outerjoin(Venue, (Venue.sport_id == Sport.id) & Venue.is_active.is_(True))
        .where(Sport.is_active.is_(True))
        .order_by(Sport.name, Sport.id, Venue.name, Venue.id)
    )
    grouped: dict[int, tuple[Sport, list[Venue]]] = {}
    for sport, venue in await session.execute(stmt):
        entry = grouped.setdefault(sport.id, (sport, []))
        if venue is not None:
            entry[1].append(venue)
    return list(grouped.values())


async def get_venue(session: AsyncSession, venue_id: int) -> Venue | None:
    """The court with this id, active or not, without locking it; ``None`` if unknown."""
    return await session.get(Venue, venue_id, populate_existing=True)


async def lock_sport_shared(session: AsyncSession, sport_id: int) -> Sport | None:
    """Lock and re-read a sport ``FOR SHARE`` until the transaction ends, or ``None``.

    The second lock of a booking: bookings on other courts of the sport still run in parallel,
    while every sport ``PATCH`` and court creation (``FOR UPDATE``) wait. Never upgrade it.
    """
    stmt = (
        select(Sport)
        .where(Sport.id == sport_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_venue(session: AsyncSession, venue_id: int) -> Venue | None:
    """Lock and re-read a court ``FOR UPDATE`` until the transaction ends, or ``None``.

    The third lock of a booking: all bookings, block saves and deactivations of one court run
    one at a time.
    """
    stmt = (
        select(Venue)
        .where(Venue.id == venue_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()
