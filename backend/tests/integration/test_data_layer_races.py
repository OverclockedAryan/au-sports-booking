"""Races on the data layer's own guards, with real parallel transactions and no app lock.

The booking service's venue lock (#51) is the main guard; these tests take it away on purpose
and show what the database itself still promises: the two partial unique indexes on ``bookings``
and the ``ex_admin_blocks_no_overlap`` exclusion constraint each let exactly one of two racing
transactions win, whatever the commit order, and the seed's advisory lock makes two seeds at once
behave like one.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.errors import ErrorCode
from app.core.time import IST
from app.db.errors import constraint_name, map_integrity_error
from app.models import AdminBlock, AuditLog, Booking, Program, Sport, User, Venue
from app.models.enums import BookingStatus
from app.repositories.system_settings import (
    get_system_settings,
    get_system_settings_for_update,
)
from app.seed.cli import SEED_LOCK_KEY, run_seed
from tests.conftest import CommittedDb, run_concurrently
from tests.factories import make_block, make_booking, make_staff, make_student, make_venue

pytestmark = [pytest.mark.db, pytest.mark.slow]

SLOT = datetime(2026, 12, 14, 17, 0, tzinfo=IST)
SEED_NOW = datetime(2026, 12, 14, 14, 20, tzinfo=IST)
# How often and how long a test polls for a statement to show up as blocked in pg_locks /
# pg_stat_activity (20 s in all).
POLL_SECONDS = 0.05
POLLS = 400


async def _wait_until(check: Callable[[], Awaitable[bool]]) -> None:
    """Poll ``check`` until it is true; fail the test instead of hanging."""
    for _ in range(POLLS):
        if await check():
            return
        await asyncio.sleep(POLL_SECONDS)
    pytest.fail("timed out waiting for a blocked transaction")


async def _blocked_backends(engine: AsyncEngine, pids: list[int]) -> int:
    """How many of ``pids`` are waiting on a lock right now."""
    async with engine.connect() as conn:
        return (
            await conn.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE pid = ANY(:pids) AND wait_event_type = 'Lock'"
                ),
                {"pids": pids},
            )
        ) or 0


def _sqlstate(exc: BaseException) -> str | None:
    sqlstate = getattr(getattr(exc, "orig", None), "sqlstate", None)
    return sqlstate if isinstance(sqlstate, str) else None


# --- bookings: partial unique indexes -----------------------------------------------------


async def test_one_student_racing_for_two_spots_in_one_slot_gets_one(
    committed_db: CommittedDb,
) -> None:
    async with committed_db.session() as setup:
        court = await make_venue(setup, capacity=4)
        student = await make_student(setup)
        await setup.commit()

    both_open = asyncio.Barrier(2)

    async def book(spot_no: int) -> None:
        async with committed_db.session() as session, session.begin():
            await session.execute(text("SELECT 1"))
            await both_open.wait()
            await make_booking(session, student, court, SLOT, spot_no=spot_no)

    outcomes = await run_concurrently(book(1), book(2))

    losers = [outcome for outcome in outcomes if isinstance(outcome, IntegrityError)]
    assert outcomes.count(None) == 1
    assert len(losers) == 1
    assert constraint_name(losers[0]) == "uq_bookings_venue_start_user"
    mapped = map_integrity_error(losers[0])
    assert mapped is not None
    assert (mapped.status_code, mapped.error_code) == (409, ErrorCode.ALREADY_BOOKED_THIS_SLOT)
    async with committed_db.session() as check:
        assert await check.scalar(select(func.count()).select_from(Booking)) == 1


async def test_two_students_racing_for_the_last_spot(committed_db: CommittedDb) -> None:
    async with committed_db.session() as setup:
        court = await make_venue(setup, capacity=2)
        first = await make_student(setup)
        await make_booking(setup, first, court, SLOT)  # spot 1
        racers = [await make_student(setup) for _ in range(2)]
        await setup.commit()

    both_open = asyncio.Barrier(2)

    async def book_last_spot(student: User) -> None:
        async with committed_db.session() as session, session.begin():
            await session.execute(text("SELECT 1"))
            await both_open.wait()
            # Each transaction sees spot 2 free (READ COMMITTED, the other has not committed).
            await make_booking(session, student, court, SLOT)

    outcomes = await run_concurrently(*(book_last_spot(student) for student in racers))

    losers = [outcome for outcome in outcomes if isinstance(outcome, IntegrityError)]
    assert outcomes.count(None) == 1
    assert [constraint_name(loser) for loser in losers] == ["uq_bookings_venue_start_spot"]
    async with committed_db.session() as check:
        spots = sorted(
            (
                await check.scalars(
                    select(Booking.spot_no).where(Booking.status == BookingStatus.CONFIRMED)
                )
            ).all()
        )
    assert spots == [1, 2]


@pytest.mark.parametrize("canceller_commits", [True, False])
async def test_booking_a_spot_while_its_cancellation_is_in_flight(
    committed_db: CommittedDb, canceller_commits: bool
) -> None:
    """The new booking waits for the cancelling transaction and follows its outcome."""
    async with committed_db.session() as setup:
        court = await make_venue(setup, capacity=1)
        holder, newcomer = await make_student(setup), await make_student(setup)
        held = await make_booking(setup, holder, court, SLOT)
        await setup.commit()

    cancelled = asyncio.Event()
    pids: list[int] = []

    async def cancel() -> None:
        async with committed_db.session() as session:
            await session.execute(
                update(Booking)
                .where(Booking.id == held.id)
                .values(status=BookingStatus.CANCELLED_BY_USER)
            )
            cancelled.set()
            # Keep the transaction open until the booking below is blocked on it.
            await _wait_until(lambda: _is_blocked(committed_db.engine, pids))
            if canceller_commits:
                await session.commit()
            else:
                await session.rollback()

    async def book() -> None:
        await cancelled.wait()
        async with committed_db.session() as session, session.begin():
            pids.append(await session.scalar(text("SELECT pg_backend_pid()")) or 0)
            await make_booking(session, newcomer, court, SLOT, spot_no=1)

    outcomes = await run_concurrently(cancel(), book())

    assert outcomes[0] is None
    if canceller_commits:
        assert outcomes[1] is None
    else:
        assert isinstance(outcomes[1], IntegrityError)
        assert constraint_name(outcomes[1]) == "uq_bookings_venue_start_spot"
    async with committed_db.session() as check:
        confirmed = (
            await check.scalars(select(Booking.user_id).where(Booking.status == "CONFIRMED"))
        ).all()
    assert confirmed == [newcomer.id if canceller_commits else holder.id]


async def _is_blocked(engine: AsyncEngine, pids: list[int]) -> bool:
    return bool(pids) and await _blocked_backends(engine, pids) == len(pids)


# --- admin_blocks: the exclusion constraint -----------------------------------------------


@pytest.mark.parametrize(
    ("second_start", "second_end", "overlaps"),
    [
        (SLOT + timedelta(minutes=30), SLOT + timedelta(minutes=90), True),
        (SLOT, SLOT + timedelta(hours=1), True),  # identical
        (SLOT + timedelta(hours=1), SLOT + timedelta(hours=2), False),  # touching
    ],
)
async def test_two_blocks_racing_on_one_court(
    committed_db: CommittedDb,
    second_start: datetime,
    second_end: datetime,
    overlaps: bool,
) -> None:
    async with committed_db.session() as setup:
        court = await make_venue(setup)
        admin = await make_staff(setup)
        await setup.commit()

    both_open = asyncio.Barrier(2)

    async def block(start: datetime, end: datetime) -> None:
        async with committed_db.session() as session, session.begin():
            await session.execute(text("SELECT 1"))
            await both_open.wait()
            await make_block(session, court, start, end, created_by=admin)

    outcomes = await run_concurrently(
        block(SLOT, SLOT + timedelta(hours=1)), block(second_start, second_end)
    )

    errors = [outcome for outcome in outcomes if outcome is not None]
    if overlaps:
        assert outcomes.count(None) == 1, outcomes
        assert len(errors) == 1, outcomes
        # Each insert can find the other's uncommitted row and wait for it; PostgreSQL then
        # either reports the overlap (23P01) or breaks the wait cycle as a deadlock (40P01).
        # Never both rows: that is the guarantee. (The block service avoids the deadlock by
        # locking the venue row first.)
        assert _sqlstate(errors[0]) in {"23P01", "40P01"}, outcomes
        if _sqlstate(errors[0]) == "23P01":
            assert isinstance(errors[0], IntegrityError)
            assert constraint_name(errors[0]) == "ex_admin_blocks_no_overlap"
            mapped = map_integrity_error(errors[0])
            assert mapped is not None
            assert (mapped.status_code, mapped.error_code) == (409, ErrorCode.SLOT_UNAVAILABLE)
    else:
        assert outcomes == [None, None], outcomes
    async with committed_db.session() as check:
        count = await check.scalar(select(func.count()).select_from(AdminBlock))
    assert count == (1 if overlaps else 2)


# --- the seed: advisory lock ----------------------------------------------------------------


async def _seed_counts(session: AsyncSession) -> dict[str, int]:
    counts: dict[str, int] = {}
    for model in (Sport, Venue, Program, User, Booking, AdminBlock, AuditLog):
        counts[model.__tablename__] = (
            await session.scalar(select(func.count()).select_from(model))
        ) or 0
    counts["system_settings"] = (
        await session.scalar(text("SELECT count(*) FROM system_settings"))
    ) or 0
    return counts


async def _advisory_waiters(engine: AsyncEngine) -> int:
    async with engine.connect() as conn:
        return (
            await conn.scalar(
                text(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                    "AND NOT granted AND objid = :key"
                ),
                {"key": SEED_LOCK_KEY},
            )
        ) or 0


@pytest.mark.parametrize("dev", [False, True])
async def test_two_seeds_at_once_insert_everything_exactly_once(
    committed_db: CommittedDb, tmp_path: Path, dev: bool
) -> None:
    engine = committed_db.engine
    url = engine.url.render_as_string(hide_password=False)
    storage = tmp_path / "id-cards"

    # Hold the seed's lock, start two seeds, and let them go only once both wait for it: they
    # then really run at the same time, and only the lock keeps them apart.
    async with engine.connect() as holder:
        await holder.execute(text("SELECT pg_advisory_lock(:key)"), {"key": SEED_LOCK_KEY})
        seeds = [
            asyncio.create_task(run_seed(url, dev=dev, storage_dir=storage, now=SEED_NOW))
            for _ in range(2)
        ]
        try:

            async def both_waiting() -> bool:
                return await _advisory_waiters(engine) == 2

            await _wait_until(both_waiting)
        finally:
            await holder.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": SEED_LOCK_KEY})
        outcomes = await run_concurrently(*seeds)

    assert outcomes == [None, None]
    async with committed_db.session() as check:
        after_two = await _seed_counts(check)

    # A third, lone run changes nothing: the two racing runs left exactly one seed's rows.
    await run_seed(url, dev=dev, storage_dir=storage, now=SEED_NOW)
    async with committed_db.session() as check:
        assert await _seed_counts(check) == after_two
        stored = (
            await check.execute(
                select(User.id_card_front_path, User.id_card_back_path).where(
                    User.id_card_front_path.is_not(None)
                )
            )
        ).all()

    assert after_two["system_settings"] == 1
    # Only the dev seed adds (sample) sports and courts; the production seed adds none (#152).
    assert (after_two["sports"], after_two["venues"]) == ((6, 9) if dev else (0, 0))
    if dev:
        assert after_two["users"] == 19
        # Every photo file belongs to a stored path: the waiting run wrote none of its own.
        files = sorted(path for path in storage.rglob("*") if path.is_file())
        assert len(files) == 2 * len(stored) == 28
    else:
        assert after_two["users"] == after_two["bookings"] == 0
        assert not storage.exists()


# --- system_settings: the FOR UPDATE read ------------------------------------------------------


async def test_two_settings_saves_never_lose_an_update(committed_db: CommittedDb) -> None:
    """Read-modify-write under get_system_settings_for_update: the second waits for the first
    and then reads its value, so both increments land."""
    async with committed_db.session() as setup:
        await setup.execute(text("INSERT INTO system_settings (id) VALUES (1)"))
        await setup.commit()

    pids: list[int] = []
    first_locked = asyncio.Event()

    async def first() -> None:
        async with committed_db.session() as session, session.begin():
            settings = await get_system_settings_for_update(session)
            first_locked.set()
            await _wait_until(lambda: _is_blocked(committed_db.engine, pids))
            settings.default_daily_quota += 1

    async def second() -> None:
        await first_locked.wait()
        async with committed_db.session() as session, session.begin():
            pids.append(await session.scalar(text("SELECT pg_backend_pid()")) or 0)
            settings = await get_system_settings_for_update(session)
            settings.default_daily_quota += 1

    assert await run_concurrently(first(), second()) == [None, None]
    async with committed_db.session() as check:
        assert (await get_system_settings(check)).default_daily_quota == 3
