"""``book_spot`` called directly on PostgreSQL (#51): lock order and modes, flags, re-reads.

``POST /bookings`` itself is covered in ``tests/integration/test_bookings_api.py`` and the real
races in ``tests/concurrency``. Here the service is called the way a future staff manual booking
or undo no-show would call it, and the windows between the unlocked read and the locks are
simulated by patching one repository function at a time. Clock: Monday 2026-12-14 07:00 IST.
"""

from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import event, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.errors import ApiError, ErrorCode
from app.core.time import IST
from app.models import Booking, User, Venue
from app.models.enums import BookingStatus, VerificationStatus
from app.repositories import admin_blocks as blocks_repo
from app.repositories import bookings as bookings_repo
from app.repositories import sports as sports_repo
from app.repositories import users as users_repo
from app.services import bookings as bookings_service
from app.services.bookings import book_spot
from tests.factories import make_booking, make_settings, make_sport, make_student, make_venue

pytestmark = pytest.mark.db

NOW = datetime(2026, 12, 14, 7, 0, tzinfo=IST)


def at(hour: int, minute: int = 0, day: int = 14) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=IST)


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


async def call(
    session: AsyncSession,
    student: User,
    venue: Venue,
    start: datetime,
    end: datetime | None = None,
    *,
    now: datetime = NOW,
    **flags: bool,
) -> Any:
    return await book_spot(
        session,
        student=student,
        venue_id=venue.id,
        start=start,
        end=end or start + timedelta(hours=1),
        now=now,
        **flags,
    )


async def refused(coro: Any, status: int, code: ErrorCode) -> ApiError:
    with pytest.raises(ApiError) as info:
        await coro
    assert (info.value.status_code, info.value.error_code) == (status, code)
    return info.value


async def confirmed(session: AsyncSession, venue: Venue) -> int:
    stmt = select(func.count()).where(
        Booking.venue_id == venue.id, Booking.status == BookingStatus.CONFIRMED
    )
    return int((await session.execute(stmt)).scalar_one())


# --- Lock order and modes ----------------------------------------------------------------------


@pytest.fixture
def statements(migrated_engine: AsyncEngine) -> Iterator[list[str]]:
    """Every SQL statement sent while the test runs, in order."""
    sent: list[str] = []

    def record(*args: Any) -> None:
        sent.append(" ".join(str(args[2]).split()))

    event.listen(migrated_engine.sync_engine, "before_cursor_execute", record)
    try:
        yield sent
    finally:
        event.remove(migrated_engine.sync_engine, "before_cursor_execute", record)


def _index(statements: list[str], predicate: Callable[[str], bool]) -> int:
    matches = [i for i, sql in enumerate(statements) if predicate(sql)]
    assert len(matches) == 1, matches
    return matches[0]


async def test_locks_users_then_sports_then_venues_in_their_documented_modes(
    db_session: AsyncSession, statements: list[str]
) -> None:
    venue = await make_venue(db_session, capacity=4)
    student = await make_student(db_session)
    statements.clear()

    await call(db_session, student, venue, at(9))

    user_lock = _index(statements, lambda s: "FROM users" in s and "FOR NO KEY UPDATE" in s)
    sport_lock = _index(statements, lambda s: "FROM sports" in s and s.endswith("FOR SHARE"))
    venue_lock = _index(statements, lambda s: "FROM venues" in s and s.endswith("FOR UPDATE"))
    assert user_lock < sport_lock < venue_lock
    # Only one unlocked read comes first: the venue's sport, to know which sport to lock.
    first_reads = [s for s in statements[:user_lock] if s.startswith("SELECT")]
    assert len(first_reads) == 1 and "FROM venues" in first_reads[0]
    # Never FOR UPDATE on users (foreign-key checks take FOR KEY SHARE) nor on sports.
    assert not any("FROM users" in s and s.endswith(" FOR UPDATE") for s in statements)
    assert not any("FROM sports" in s and s.endswith(" FOR UPDATE") for s in statements)
    # Every check reads after all three locks are held.
    later = [s for s in statements[venue_lock + 1 :] if s.startswith("SELECT")]
    assert any("FROM system_settings" in s for s in later)
    assert any("FROM admin_blocks" in s for s in later)
    assert sum("FROM bookings" in s for s in later) >= 3  # one-spot, quota, capacity
    assert all(
        "FROM bookings" not in s and "FROM admin_blocks" not in s for s in statements[:venue_lock]
    )


async def test_every_check_runs_after_the_locks_in_the_documented_order(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    venue = await make_venue(db_session, capacity=4)
    student = await make_student(db_session)
    calls: list[str] = []

    def spy(module: Any, name: str, label: str) -> None:
        real = getattr(module, name)

        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            calls.append(label)
            return await real(*args, **kwargs)

        monkeypatch.setattr(module, name, wrapper)

    spy(sports_repo, "get_venue", "read venue")
    spy(users_repo, "get_for_update", "lock user")
    spy(sports_repo, "lock_sport_shared", "lock sport")
    spy(sports_repo, "lock_venue", "lock venue")
    spy(bookings_service, "get_system_settings", "settings")
    spy(blocks_repo, "find_overlapping", "blocks")
    spy(blocks_repo, "list_for_day", "day blocks")
    spy(bookings_repo, "user_has_confirmed_overlapping", "one spot")
    spy(bookings_repo, "list_quota_bookings_for_user_on_day", "quota")
    spy(bookings_repo, "count_confirmed_overlapping", "capacity")
    spy(bookings_repo, "taken_spot_numbers", "spots")
    spy(bookings_repo, "add_booking", "insert")

    await call(db_session, student, venue, at(9))

    assert calls == [
        "read venue",
        "lock user",
        "lock sport",
        "lock venue",
        "settings",
        "blocks",
        "day blocks",
        "one spot",
        "quota",
        "capacity",
        "spots",
        "insert",
    ]


# --- Everything is re-read under the locks -----------------------------------------------------


async def test_a_stale_student_object_is_re_read_under_the_lock(
    db_session: AsyncSession,
) -> None:
    """The caller's copy says APPROVED; the row says REVOKED (a revoke committed meanwhile)."""
    venue = await make_venue(db_session)
    student = await make_student(db_session)
    await db_session.execute(
        update(User)
        .where(User.id == student.id)
        .values(verification_status=VerificationStatus.REVOKED)
        .execution_options(synchronize_session=False)
    )
    assert student.verification_status is VerificationStatus.APPROVED  # still the stale copy

    await refused(call(db_session, student, venue, at(9)), 403, ErrorCode.ACCOUNT_UNVERIFIED)


async def test_a_stale_court_object_is_re_read_under_the_lock(db_session: AsyncSession) -> None:
    """The session holds the court with capacity 2; it was cut to 1 meanwhile."""
    venue = await make_venue(db_session, capacity=2)
    await make_booking(db_session, await make_student(db_session), venue, at(9))
    await db_session.execute(
        update(Venue)
        .where(Venue.id == venue.id)
        .values(capacity=1)
        .execution_options(synchronize_session=False)
    )
    assert venue.capacity == 2

    newcomer = await make_student(db_session)
    await refused(call(db_session, newcomer, venue, at(9)), 409, ErrorCode.SLOT_FULL)


async def test_court_moved_to_another_sport_before_the_locks_is_rejected(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The unlocked read saw the old sport; under the locks the court belongs to another one."""
    venue = await make_venue(db_session)
    elsewhere = await make_sport(db_session)
    student = await make_student(db_session)

    async def stale_read(_session: AsyncSession, venue_id: int) -> Venue:
        return Venue(id=venue_id, sport_id=elsewhere.id, name="old", capacity=1, is_active=True)

    monkeypatch.setattr(sports_repo, "get_venue", stale_read)
    await refused(call(db_session, student, venue, at(9)), 409, ErrorCode.SLOT_UNAVAILABLE)
    assert await confirmed(db_session, venue) == 0


@pytest.mark.parametrize("vanished", ["lock_sport_shared", "lock_venue"])
async def test_court_or_sport_gone_before_the_locks_is_404(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, vanished: str
) -> None:
    venue = await make_venue(db_session)
    student = await make_student(db_session)

    async def gone(*_args: object) -> None:
        return None

    monkeypatch.setattr(sports_repo, vanished, gone)
    await refused(call(db_session, student, venue, at(9)), 404, ErrorCode.NOT_FOUND)


async def test_student_deleted_before_the_lock_is_401(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    venue = await make_venue(db_session)
    student = await make_student(db_session)

    async def gone(*_args: object) -> None:
        return None

    monkeypatch.setattr(users_repo, "get_for_update", gone)
    await refused(call(db_session, student, venue, at(9)), 401, ErrorCode.UNAUTHENTICATED)


# --- Flags for the staff manual booking ---------------------------------------------------------


async def test_enforce_quota_false_books_past_the_quota(db_session: AsyncSession) -> None:
    sport = await make_sport(db_session)
    first, second = await make_venue(db_session, sport), await make_venue(db_session, sport)
    student = await make_student(db_session)
    await call(db_session, student, first, at(9))
    await refused(call(db_session, student, second, at(11)), 409, ErrorCode.QUOTA_EXCEEDED)

    out = await call(db_session, student, second, at(11), enforce_quota=False)

    assert out.status is BookingStatus.CONFIRMED


async def test_enforce_quota_false_still_allows_one_spot_per_slot(
    db_session: AsyncSession,
) -> None:
    venue = await make_venue(db_session, capacity=4)
    student = await make_student(db_session)
    await call(db_session, student, venue, at(9))
    await refused(
        call(db_session, student, venue, at(9), enforce_quota=False),
        409,
        ErrorCode.ALREADY_BOOKED_THIS_SLOT,
    )


async def test_enforce_window_false_books_beyond_the_advance_window(
    db_session: AsyncSession,
) -> None:
    venue = await make_venue(db_session)
    student = await make_student(db_session)  # verified for 180 days
    await refused(call(db_session, student, venue, at(9, day=20)), 400, ErrorCode.INVALID_WINDOW)

    out = await call(db_session, student, venue, at(9, day=20), enforce_window=False)

    assert out.booking_date == date(2026, 12, 20)


@pytest.mark.parametrize(
    ("start", "end", "status", "code"),
    [
        (at(9, day=13), at(10, day=13), 400, ErrorCode.INVALID_WINDOW),  # yesterday
        (at(9, 30), at(10, 30), 400, ErrorCode.INVALID_WINDOW),  # not a slot
        (at(7), at(8), 400, ErrorCode.INVALID_WINDOW),  # before opening
        (at(9, day=31), at(10, day=31), 403, ErrorCode.ACCOUNT_UNVERIFIED),  # after verified_until
    ],
)
async def test_enforce_window_false_keeps_the_other_rules(
    db_session: AsyncSession, start: datetime, end: datetime, status: int, code: ErrorCode
) -> None:
    venue = await make_venue(db_session)
    student = await make_student(db_session, verified_until=date(2026, 12, 30))
    await refused(call(db_session, student, venue, start, end, enforce_window=False), status, code)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Product question: booking-engine.md section 3 lets a manual booking bypass only "
        "advance_booking_days, but enforce_window=False also skips the walk-in cutoff (maybe "
        "meant for undo no-show, #56). Decide when the first caller (#56 or the manual "
        "booking) is built."
    ),
)
async def test_enforce_window_false_still_applies_the_walk_in_cutoff(
    db_session: AsyncSession,
) -> None:
    venue = await make_venue(db_session)
    student = await make_student(db_session)
    late = datetime(2026, 12, 14, 12, 50, tzinfo=IST)  # 10 minutes left of 12:00-13:00
    await refused(
        call(db_session, student, venue, at(12), now=late, enforce_window=False),
        400,
        ErrorCode.INVALID_WINDOW,
    )


# --- Clock, response and backstop ----------------------------------------------------------------


async def test_now_and_the_window_may_be_in_any_zone(db_session: AsyncSession) -> None:
    venue = await make_venue(db_session)
    student = await make_student(db_session)
    new_york = timezone(timedelta(hours=-5))
    out = await call(
        db_session,
        student,
        venue,
        at(9).astimezone(new_york),
        at(10).astimezone(UTC),
        now=NOW.astimezone(UTC),
    )
    assert out.start_time == at(9) and out.end_time == at(10)
    assert out.start_time.utcoffset() == timedelta(hours=5, minutes=30)
    assert out.created_at == NOW and out.created_at.utcoffset() == timedelta(hours=5, minutes=30)
    assert out.booking_date == date(2026, 12, 14)


async def test_unmapped_integrity_error_is_re_raised_not_mapped(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CHECK violation is a programming error: re-raised for the generic 500 handler."""
    venue = await make_venue(db_session)
    student = await make_student(db_session)
    monkeypatch.setattr(bookings_repo, "lowest_free_spot", lambda *_args: 0)  # spot_no >= 1

    with pytest.raises(IntegrityError, match="ck_bookings_spot_no_min"):
        await call(db_session, student, venue, at(9))
