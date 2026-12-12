"""Fixtures for the concurrency suite: the real app with a session per request, clock frozen."""

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.errors import ApiError
from app.db.error_info import constraint_name
from app.db.errors import map_integrity_error
from app.services import bookings as bookings_service
from tests.concurrency.harness import NOW, Race
from tests.conftest import CommittedDb, FreezeTime


@pytest.fixture
def race(migrated_engine: AsyncEngine, committed_db: CommittedDb, frozen_time: FreezeTime) -> Race:
    """A ``Race`` on the migrated test database, tables emptied around the test."""
    frozen_time(NOW)
    return Race(migrated_engine)


@pytest.fixture
def backstop_hits(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Names of the constraints ``book_spot`` hit at its insert (step 11, the database backstop).

    Under the locks the backstop never fires: the venue lock serialises the count and the spot
    choice for a court, the user lock one student's requests. The unique indexes alone also turn
    a race into one 201 and the rest 409s, so a scenario whose tally is right could still be
    passing without its lock. Asserting that this list stays empty is what makes scenarios 1-3,
    5 and 6 fail when a lock is removed.
    """
    hits: list[str] = []

    def spy(exc: IntegrityError) -> ApiError | None:
        hits.append(constraint_name(exc) or "<unnamed>")
        return map_integrity_error(exc)

    monkeypatch.setattr(bookings_service, "map_integrity_error", spy)
    return hits
