"""Base seed for every environment, production included: the settings row, nothing else.

Idempotent and never overwrites what a Super admin changed: the settings row is only inserted when
missing (its server defaults are the documented ones, #17). No sports or courts (decision #61,
#152): a Super admin enters the real ones on Courts & spots, each a whole court
(``venues.capacity`` defaults to 1); sample courts are only in the dev seed (``app/seed/dev.py``).
No programmes and no users: production gets its first Super admin from ``SUPER_ADMIN_EMAILS`` at
first sign-in.
"""

from dataclasses import dataclass
from typing import Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.system_settings import SETTINGS_ID

# Only the id: every other column takes its server default (SETTINGS_DEFAULTS), including
# verification_validity_months = 6 (everyone renews every 6 months, ADR-012).
INSERT_SETTINGS_ROW: Final = text(
    "INSERT INTO system_settings (id) VALUES (:id) ON CONFLICT (id) DO NOTHING RETURNING id"
)


@dataclass(frozen=True)
class BaseSeedResult:
    """What one base seed run created."""

    settings_created: bool

    @property
    def changed(self) -> bool:
        """True when the run inserted anything."""
        return self.settings_created


async def seed_base(session: AsyncSession) -> BaseSeedResult:
    """Insert the settings row if it is missing.

    Never commits: the caller owns the transaction.
    """
    inserted = await session.execute(INSERT_SETTINGS_ROW, {"id": SETTINGS_ID})
    return BaseSeedResult(settings_created=inserted.scalar_one_or_none() is not None)
