"""Queries for the single ``system_settings`` row (database.md; permissions.md §4)."""

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.system_settings import SETTINGS_ID, SystemSettings

MISSING_ROW_MESSAGE = "system_settings row missing - run python -m app.seed"


def _settings_row() -> Select[SystemSettings]:
    # populate_existing refreshes an instance already in the session, so a value read earlier in
    # the same session never hides a newer one.
    return (
        select(SystemSettings)
        .where(SystemSettings.id == SETTINGS_ID)
        .execution_options(populate_existing=True)
    )


async def _load(session: AsyncSession, statement: Select[SystemSettings]) -> SystemSettings:
    settings = (await session.execute(statement)).scalar_one_or_none()
    if settings is None:
        raise RuntimeError(MISSING_ROW_MESSAGE)
    return settings


async def get_system_settings(session: AsyncSession) -> SystemSettings:
    """Load the settings row from the database, never from a cache.

    Raises ``RuntimeError`` when the row does not exist (the seed creates it).
    """
    return await _load(session, _settings_row())


async def get_system_settings_for_update(session: AsyncSession) -> SystemSettings:
    """Load the settings row and lock it ``FOR UPDATE`` until the transaction ends.

    For the settings API (#69), which reads, validates and saves the row in one transaction.
    Raises ``RuntimeError`` when the row does not exist.
    """
    return await _load(session, _settings_row().with_for_update())
