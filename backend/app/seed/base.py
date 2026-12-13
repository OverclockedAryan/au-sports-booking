"""Base seed for every environment: the settings row and placeholder sports and courts.

Idempotent and never overwrites what a Super admin changed: the settings row is only inserted when
missing (its server defaults are the documented ones, #17), and sports and courts only when
``sports`` is empty, so renamed, closed or re-sized courts are never re-created. No programmes and
no users: production gets its first Super admin from ``SUPER_ADMIN_EMAILS`` at first sign-in.
"""

from dataclasses import dataclass
from typing import Final

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.sport import Sport, Venue
from app.models.system_settings import SETTINGS_ID

# Placeholders until the sports office confirms the real list and capacities (open item 6, #61).
# Capacity 1 = whole court; > 1 = shared spots (ADR-008).
PLACEHOLDER_SPORTS: Final[tuple[tuple[str, tuple[tuple[str, int], ...]], ...]] = (
    ("Badminton", (("Badminton Court 1", 4), ("Badminton Court 2", 4), ("Badminton Court 3", 4))),
    ("Table Tennis", (("Table 1", 2), ("Table 2", 2))),
    ("Tennis", (("Tennis Court", 1),)),
    ("Basketball", (("Basketball Court", 1),)),
    ("Football", (("Football Ground", 1),)),
    ("Hockey", (("Hockey Ground", 1),)),
)

# Only the id: every other column takes its server default (SETTINGS_DEFAULTS), including
# verification_validity_months = 6 (everyone renews every 6 months, ADR-012).
INSERT_SETTINGS_ROW: Final = text(
    "INSERT INTO system_settings (id) VALUES (:id) ON CONFLICT (id) DO NOTHING RETURNING id"
)


@dataclass(frozen=True)
class BaseSeedResult:
    """What one base seed run created."""

    settings_created: bool
    sports_created: int
    courts_created: int

    @property
    def changed(self) -> bool:
        """True when the run inserted anything."""
        return self.settings_created or self.sports_created > 0 or self.courts_created > 0


async def seed_base(session: AsyncSession) -> BaseSeedResult:
    """Insert the settings row if missing, and the placeholder sports if there are no sports.

    Flushes but never commits: the caller owns the transaction.
    """
    inserted = await session.execute(INSERT_SETTINGS_ROW, {"id": SETTINGS_ID})
    settings_created = inserted.scalar_one_or_none() is not None

    if await session.scalar(select(Sport.id).limit(1)) is not None:
        return BaseSeedResult(settings_created, sports_created=0, courts_created=0)

    sports = [
        Sport(
            name=sport_name,
            is_active=True,
            venues=[
                Venue(name=court_name, capacity=capacity, is_active=True)
                for court_name, capacity in courts
            ],
        )
        for sport_name, courts in PLACEHOLDER_SPORTS
    ]
    session.add_all(sports)
    await session.flush()
    return BaseSeedResult(
        settings_created,
        sports_created=len(sports),
        courts_created=sum(len(courts) for _, courts in PLACEHOLDER_SPORTS),
    )
