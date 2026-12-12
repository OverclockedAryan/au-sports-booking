"""Rows and times shared by the admin_blocks table and repository tests."""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST
from app.models import AdminBlock, Sport, User, Venue
from app.models.enums import Role, VerificationStatus

MONDAY = date(2026, 12, 14)


def at(hhmm: str, day: date = MONDAY) -> datetime:
    """IST datetime for ``"HH:MM"`` on ``day``."""
    hours, minutes = (int(part) for part in hhmm.split(":"))
    return datetime.combine(day, time(hours, minutes), tzinfo=IST)


@dataclass(frozen=True)
class Courts:
    """Ids of the committed rows a block needs."""

    venue_ids: list[int]
    admin_id: uuid.UUID


async def make_courts(session: AsyncSession, count: int = 2) -> Courts:
    """Commit a sport with ``count`` shared courts and a Super admin.

    Committed, so a rollback after an expected violation keeps them.
    """
    sport = Sport(name="Badminton")
    admin = User(
        email="sonia.mehta@ahduni.edu.in",
        full_name="Sonia Mehta",
        role=Role.SUPER_ADMIN,
        verification_status=VerificationStatus.APPROVED,
    )
    session.add_all([sport, admin])
    await session.flush()
    venues = [
        Venue(sport_id=sport.id, name=f"Court {number}", capacity=4)
        for number in range(1, count + 1)
    ]
    session.add_all(venues)
    await session.commit()
    return Courts(venue_ids=[venue.id for venue in venues], admin_id=admin.id)


def block(
    courts: Courts,
    start: datetime,
    end: datetime,
    *,
    court: int = 0,
    reason: str = "Practice",
    group: uuid.UUID | None = None,
) -> AdminBlock:
    """An unsaved block on ``courts.venue_ids[court]``, dated by ``start`` in IST."""
    return AdminBlock(
        venue_id=courts.venue_ids[court],
        recurrence_group_id=group,
        block_date=start.astimezone(IST).date(),
        start_time=start,
        end_time=end,
        reason=reason,
        created_by=courts.admin_id,
    )
