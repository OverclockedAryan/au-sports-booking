"""``committed_db`` and ``run_concurrently``: real commits and truly parallel transactions (#21).

The sample race inserts the same spot from ten transactions with no lock at all, so only the
``uq_bookings_venue_start_spot`` index decides. The real booking service and its concurrency
suite (venue lock, 201 vs 409 over HTTP) come with #51 and #59.
"""

import asyncio
from datetime import datetime

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.errors import ErrorCode
from app.core.time import IST
from app.db.errors import constraint_name, map_integrity_error
from app.models import AuditLog, Booking, User, Venue
from app.models.enums import AuditAction, AuditTarget, BookingStatus
from app.repositories.audit_logs import add_audit_log
from tests.conftest import CommittedDb, run_concurrently, truncate_all_tables
from tests.factories import make_booking, make_staff, make_student, make_venue

pytestmark = [pytest.mark.db, pytest.mark.slow]

SLOT = datetime(2026, 12, 14, 17, 0, tzinfo=IST)
PARALLEL = 10


async def _count(engine: AsyncEngine, model: type[object]) -> int:
    async with engine.connect() as conn:
        return (await conn.execute(select(func.count()).select_from(model))).scalar_one()


async def test_ten_parallel_inserts_of_one_spot_give_one_winner(committed_db: CommittedDb) -> None:
    async with committed_db.session() as setup:
        court = await make_venue(setup, capacity=4)
        students = [await make_student(setup) for _ in range(PARALLEL)]
        await setup.commit()

    # The barriers are load-bearing: without them the ten transactions could run one after
    # another and the outcome below (one winner, nine unique violations) would look the same.
    all_open = asyncio.Barrier(PARALLEL)
    checked = asyncio.Barrier(PARALLEL)
    backend_pids: list[int] = []
    open_transactions: list[int] = []

    async def insert_spot_one(student: User, venue: Venue) -> None:
        async with committed_db.session() as session, session.begin():
            backend_pids.append(await session.scalar(text("SELECT pg_backend_pid()")) or 0)
            # Every transaction is open before any of them writes...
            if await all_open.wait() == 0:
                # ...which one of them confirms from PostgreSQL's side, independently.
                count = await session.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE pid = ANY(:pids) AND xact_start IS NOT NULL"
                    ),
                    {"pids": backend_pids},
                )
                open_transactions.append(count or 0)
            await checked.wait()
            await make_booking(session, student, venue, SLOT, spot_no=1)

    outcomes = await run_concurrently(*(insert_spot_one(s, court) for s in students))

    assert len(set(backend_pids)) == PARALLEL  # ten separate connections
    assert open_transactions == [PARALLEL]  # all ten in a transaction at the same moment
    winners = [outcome for outcome in outcomes if outcome is None]
    losers = [outcome for outcome in outcomes if isinstance(outcome, IntegrityError)]
    assert (len(winners), len(losers)) == (1, PARALLEL - 1)
    for loser in losers:
        assert constraint_name(loser) == "uq_bookings_venue_start_spot"
        mapped = map_integrity_error(loser)
        assert mapped is not None
        assert (mapped.status_code, mapped.error_code) == (409, ErrorCode.SLOT_FULL)

    async with committed_db.session() as check:
        confirmed = (
            await check.scalars(select(Booking).where(Booking.status == BookingStatus.CONFIRMED))
        ).all()
    assert [booking.spot_no for booking in confirmed] == [1]


async def test_commits_are_visible_to_other_connections(committed_db: CommittedDb) -> None:
    async with committed_db.session() as writer:
        await make_student(writer)
        await writer.commit()

    assert await _count(committed_db.engine, User) == 1


async def test_uncommitted_work_is_rolled_back_when_sessions_close(
    committed_db: CommittedDb,
) -> None:
    session = committed_db.session()
    await make_student(session)  # never committed

    await committed_db.close()

    assert await _count(committed_db.engine, User) == 0


async def test_truncate_empties_every_table_including_audit_logs(
    committed_db: CommittedDb,
) -> None:
    """``audit_logs`` refuses DELETE, but TRUNCATE fires no row triggers."""
    async with committed_db.session() as session:
        admin = await make_staff(session)
        await add_audit_log(
            session,
            actor_id=admin.id,
            action=AuditAction.SETTINGS_UPDATED,
            target_type=AuditTarget.SYSTEM_SETTINGS,
            target_id=1,
        )
        await session.commit()
    assert await _count(committed_db.engine, AuditLog) == 1

    await truncate_all_tables(committed_db.engine)

    assert await _count(committed_db.engine, AuditLog) == 0
    assert await _count(committed_db.engine, User) == 0
    async with committed_db.engine.connect() as conn:
        version = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    assert version is not None  # migrations stay applied


async def test_identities_restart_after_cleanup(committed_db: CommittedDb) -> None:
    """The fixture truncates with RESTART IDENTITY: no rows from earlier tests, ids start at 1.

    (Rolled-back ``db_session`` tests still advance sequences, which a rollback never resets.)
    """
    async with committed_db.session() as session:
        assert await session.scalar(select(func.count()).select_from(User)) == 0
        court = await make_venue(session)
        await session.commit()

    assert court.id == 1
    assert court.sport_id == 1
