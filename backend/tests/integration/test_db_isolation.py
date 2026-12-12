"""The ``db_session`` fixture rolls back everything a test commits."""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

pytestmark = pytest.mark.db

_PROBE_EXISTS = text("SELECT to_regclass('public.isolation_probe') IS NOT NULL")


# Runs twice: whichever run comes second proves the first run's commit did not survive it.
@pytest.mark.parametrize("run", ["first", "second"])
async def test_committed_rows_are_not_visible_in_the_next_test(
    db_session: AsyncSession, migrated_engine: AsyncEngine, run: str
) -> None:
    assert (await db_session.execute(_PROBE_EXISTS)).scalar_one() is False

    await db_session.execute(text("CREATE TABLE isolation_probe (run TEXT NOT NULL)"))
    await db_session.execute(text("INSERT INTO isolation_probe (run) VALUES (:run)"), {"run": run})
    await db_session.commit()

    rows = (await db_session.execute(text("SELECT run FROM isolation_probe"))).scalars().all()
    assert rows == [run]

    # The commit only released a SAVEPOINT: other connections still cannot see the table.
    async with migrated_engine.connect() as other:
        assert (await other.execute(_PROBE_EXISTS)).scalar_one() is False
