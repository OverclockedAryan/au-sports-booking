"""Queries for the single ``system_settings`` row (database.md; permissions.md §4)."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.system_settings import SETTINGS_ID, SystemSettings

MISSING_ROW_MESSAGE = "system_settings row missing - run python -m app.seed"


async def get_system_settings(session: AsyncSession, *, for_update: bool = False) -> SystemSettings:
    """Load the settings row from the database, never from a cache.

    ``populate_existing`` refreshes an instance already in the session, so a value read earlier
    in the same session never hides a newer one. ``for_update=True`` also locks the row until the
    transaction ends (for the settings API, #69).

    Raises ``RuntimeError`` when the row does not exist (the seed creates it).
    """
    statement = (
        select(SystemSettings)
        .where(SystemSettings.id == SETTINGS_ID)
        .execution_options(populate_existing=True)
    )
    if for_update:
        statement = statement.with_for_update()
    settings = (await session.execute(statement)).scalar_one_or_none()
    if settings is None:
        raise RuntimeError(MISSING_ROW_MESSAGE)
    return settings
