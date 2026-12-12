"""Assertions shared by the database table tests."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.errors import constraint_name


@asynccontextmanager
async def expect_violation(session: AsyncSession, name: str) -> AsyncIterator[None]:
    """Assert that the block (followed by a flush) violates constraint ``name``.

    The session is rolled back to its last SAVEPOINT afterwards, so rows committed earlier in the
    test stay and the session is usable again. Objects are expired by the rollback; re-read them.

        async with expect_violation(db_session, "ck_venues_capacity_min"):
            db_session.add(Venue(sport_id=sport.id, name="Court 1", capacity=0))
    """
    with pytest.raises(IntegrityError) as excinfo:
        yield
        await session.flush()
    await session.rollback()
    assert constraint_name(excinfo.value) == name
