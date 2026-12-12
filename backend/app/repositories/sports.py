"""Queries on ``sports`` and ``venues``: reads only, no business rules, no commits.

Plain reads take no row locks; the booking transaction (#51) locks ``users`` -> ``sports`` ->
``venues`` itself (booking-engine.md section 3).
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
