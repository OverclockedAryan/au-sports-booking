"""The seed under hostile conditions: Super admin edits, odd settings, IST midnight, real runs.

``test_seed.py`` pins what a normal run creates; these tests pin what the seed must never do
(overwrite an edit, break a booking rule, leave stray photos) when the database is not the one it
expects, and run the CLI end to end against a real, committed database.
"""

import asyncio
import logging
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST, to_ist
from app.db.errors import constraint_name
from app.models import AdminBlock, Booking, Program, Sport, SystemSettings, User, Venue
from app.models.enums import BookingStatus, QuotaScope, Role, VerificationStatus
from app.seed import cli
from app.seed.base import seed_base
from app.seed.dev import seed_dev, seed_sample_courts
from tests.conftest import CommittedDb, FreezeTime
from tests.factories import make_booking, make_sport, make_student, make_venue

pytestmark = pytest.mark.db

NOW = datetime(2026, 12, 14, 14, 20, tzinfo=IST)  # Monday
TODAY = NOW.date()
EDITABLE_TABLES = ("system_settings", "programs", "sports", "venues", "users")


def _at(day: date, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute, second), tzinfo=IST)


def _student(number: int) -> str:
    return f"devseed.student{number:02d}@ahduni.edu.in"


async def _rows(session: AsyncSession, table: str) -> dict[Any, dict[str, Any]]:
    result = await session.execute(text(f"SELECT * FROM {table}"))  # noqa: S608 (test-owned names)
    return {row["id"]: dict(row) for row in result.mappings()}


async def _court(session: AsyncSession, sport: str, court: str) -> Venue:
    venue = await session.scalar(
        select(Venue).join(Sport).where(Sport.name == sport, Venue.name == court)
    )
    assert venue is not None
    return venue


async def _assert_dates_are_ist(session: AsyncSession) -> None:
    """booking_date and block_date are the IST date of start_time, never the UTC one."""
    for table, column in (("bookings", "booking_date"), ("admin_blocks", "block_date")):
        wrong = await session.scalar(
            text(
                f"SELECT count(*) FROM {table} "  # noqa: S608 (test-owned names)
                f"WHERE {column} <> (start_time AT TIME ZONE 'Asia/Kolkata')::date"
            )
        )
        assert wrong == 0, table


def _assert_booking_rules(bookings: list[Booking]) -> None:
    """One spot per student per slot, never two at once, one counted booking per sport a day."""
    by_player: dict[Any, list[Booking]] = {}
    for booking in bookings:
        by_player.setdefault(booking.user_id, []).append(booking)
    for own in by_player.values():
        for index, first in enumerate(own):
            for second in own[index + 1 :]:
                assert not (
                    first.start_time < second.end_time and second.start_time < first.end_time
                ), (first.id, second.id)
    counted = Counter(
        (b.user_id, b.sport_id, b.booking_date)
        for b in bookings
        if b.status in (BookingStatus.CONFIRMED, BookingStatus.NO_SHOW)
    )
    assert not counted or max(counted.values()) == 1


# --- Super admin edits are never overwritten -------------------------------------------------


async def test_base_seed_keeps_a_settings_row_with_every_column_edited(
    db_session: AsyncSession,
) -> None:
    await seed_base(db_session)
    admin = User(
        email="sonia.mehta@ahduni.edu.in",
        full_name="Sonia Mehta",
        role=Role.SUPER_ADMIN,
        verification_status=VerificationStatus.APPROVED,
    )
    db_session.add(admin)
    await db_session.flush()
    await db_session.execute(
        update(SystemSettings).values(
            opening_time=time(6, 30),
            closing_time=time(22, 15),
            slot_duration_mins=45,
            block_granularity_mins=5,
            max_block_series_days=30,
            quota_scope=QuotaScope.PER_COURT,
            default_daily_quota=3,
            max_courts_per_day=2,
            walk_in_cutoff_mins=0,
            enable_self_cancellation=False,
            self_cancel_cutoff_mins=0,
            advance_booking_days=7,
            no_show_after_mins=0,
            id_approver_roles=["super_admin"],
            verification_validity_months=12,
            expiry_reminder_days=0,
            updated_by=admin.id,
        )
    )
    before = await _rows(db_session, "system_settings")

    result = await seed_base(db_session)

    assert not result.settings_created
    assert await _rows(db_session, "system_settings") == before


async def test_the_base_seed_over_real_courts_and_bookings_changes_none_of_them(
    db_session: AsyncSession,
) -> None:
    # A live database (#152): a Super admin's real courts (one entered without a capacity, so a
    # whole court), a booking on it, and the old placeholder courts of a pre-#152 deploy. The
    # production seed adds the missing settings row and never adds, changes or removes a court.
    squash = await make_sport(db_session, name="Squash")
    db_session.add(Venue(sport_id=squash.id, name="Squash Court A"))
    await db_session.flush()
    court_a = await _court(db_session, "Squash", "Squash Court A")
    old = await make_sport(db_session, name="Badminton")
    await make_venue(db_session, old, name="Badminton Court 1", capacity=4)
    await make_venue(db_session, old, name="Badminton Court 2", capacity=4, is_active=False)
    student = await make_student(db_session)
    await make_booking(db_session, student, court_a, _at(TODAY + timedelta(days=1), 9))
    before = {table: await _rows(db_session, table) for table in ("sports", "venues", "bookings")}

    first = await seed_base(db_session)
    second = await seed_base(db_session)

    assert (first.settings_created, second.settings_created) == (True, False)
    assert court_a.capacity == 1
    after = {table: await _rows(db_session, table) for table in ("sports", "venues", "bookings")}
    assert after == before


async def test_the_dev_seed_never_overfills_a_real_whole_court_with_a_sample_name(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    # A developer's database already has a Super admin's whole court that happens to be called
    # like a sample one. Any sport means hands off: no sample courts, and the dev bookings
    # planned for 4 spots on "Badminton Court 1" fit into its single spot or are skipped.
    await seed_base(db_session)
    badminton = await make_sport(db_session, name="Badminton")
    db_session.add(Venue(sport_id=badminton.id, name="Badminton Court 1"))
    await db_session.flush()

    result = await seed_dev(db_session, tmp_path, NOW)

    assert result.sports_created == result.courts_created == 0
    courts = list(await db_session.scalars(select(Venue)))
    assert [(court.name, court.capacity) for court in courts] == [("Badminton Court 1", 1)]
    taken = Counter(
        b.start_time
        for b in await db_session.scalars(
            select(Booking).where(Booking.status == BookingStatus.CONFIRMED)
        )
    )
    assert taken  # the court is used ...
    assert max(taken.values()) == 1  # ... but never by two bookings in one slot
    assert {b.spot_no for b in await db_session.scalars(select(Booking))} == {1}
    _assert_booking_rules(list(await db_session.scalars(select(Booking))))


async def test_a_dev_seed_rerun_after_super_admin_edits_changes_none_of_them(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    await seed_base(db_session)
    await seed_dev(db_session, tmp_path, NOW)
    court_1 = await _court(db_session, "Badminton", "Badminton Court 1")
    table_1 = await _court(db_session, "Table Tennis", "Table 1")
    # A day of Super admin work: close a court, shrink another, change the hours and quota,
    # rename a programme, revoke a student, change a staff role, rename a staff member.
    court_1.is_active = False
    table_1.capacity = 1
    await db_session.execute(
        update(SystemSettings).values(
            opening_time=time(9, 0), closing_time=time(18, 0), default_daily_quota=3
        )
    )
    await db_session.execute(update(Program).where(Program.name == "BTech").values(name="B.Tech"))
    await db_session.execute(
        update(User)
        .where(User.email == _student(6))
        .values(verification_status=VerificationStatus.REVOKED, verified_until=None)
    )
    await db_session.execute(
        update(User)
        .where(User.email == "devseed.reception@ahduni.edu.in")
        .values(role=Role.VIEW_ONLY, full_name="Renamed by an admin")
    )
    await db_session.flush()
    court_1_id, table_1_id = court_1.id, table_1.id
    db_session.expire_all()
    before = {table: await _rows(db_session, table) for table in EDITABLE_TABLES}

    tomorrow = TODAY + timedelta(days=1)
    again = await seed_dev(db_session, tmp_path, _at(tomorrow, 10, 20))

    after = {table: await _rows(db_session, table) for table in EDITABLE_TABLES}
    for table in EDITABLE_TABLES:
        for row_id, row in before[table].items():
            assert after[table][row_id] == row, (table, row_id)
    # Create-if-missing by name: the renamed programme comes back as a new row; nothing else.
    assert again.programs_created == 1
    assert again.students_created == again.staff_created == 0
    assert [
        row["name"] for row in after["programs"].values() if row["id"] not in before["programs"]
    ] == ["BTech"]
    # Tomorrow's new bookings respect every edit.
    revoked = await db_session.scalar(select(User.id).where(User.email == _student(6)))
    new = list(await db_session.scalars(select(Booking).where(Booking.booking_date == tomorrow)))
    assert new
    assert all(b.venue_id != court_1_id for b in new)
    assert all(b.user_id != revoked for b in new)
    assert all(b.spot_no == 1 for b in new if b.venue_id == table_1_id)
    assert all(
        _at(tomorrow, 9) <= to_ist(b.start_time) and to_ist(b.end_time) <= _at(tomorrow, 18)
        for b in new
    )
    _assert_booking_rules(list(await db_session.scalars(select(Booking))))


async def test_a_capacity_lowered_before_the_dev_seed_caps_its_bookings(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    await seed_base(db_session)
    await seed_sample_courts(db_session)
    court_1 = await _court(db_session, "Badminton", "Badminton Court 1")
    court_1.capacity = 2
    await db_session.flush()

    result = await seed_dev(db_session, tmp_path, NOW)

    spots = Counter(
        (b.start_time, b.spot_no)
        for b in await db_session.scalars(select(Booking).where(Booking.venue_id == court_1.id))
    )
    # 3 + 4 planned, 2 + 2 fit; the rest are skipped, never overfilled.
    assert sorted(spots) == [
        (_at(TODAY, 15), 1),
        (_at(TODAY, 15), 2),
        (_at(TODAY, 16), 1),
        (_at(TODAY, 16), 2),
    ]
    assert result.bookings_created == 33 - 3


async def test_dev_students_that_already_exist_unapproved_get_no_bookings(
    db_session: AsyncSession, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    await seed_base(db_session)
    # Someone already holds every approved dev address, as a student still waiting for an ID
    # check: the seed must leave them as they are and book nobody.
    for number in range(6, 13):
        db_session.add(User(email=_student(number), full_name=None, role=Role.STUDENT))
    await db_session.flush()
    before = await _rows(db_session, "users")

    with caplog.at_level(logging.WARNING, logger="app.seed"):
        result = await seed_dev(db_session, tmp_path, NOW)

    assert result.bookings_created == 0
    assert result.students_created == 8
    after = await _rows(db_session, "users")
    for row_id, row in before.items():
        assert after[row_id] == row
    assert "no approved dev students" in caplog.text
    assert "devseed." not in caplog.text


# --- Settings and courts the dev seed does not expect ---------------------------------------


@pytest.mark.parametrize(
    ("opening", "closing", "slot"),
    [
        (time(8, 0), time(9, 0), 60),  # one slot a day
        (time(8, 0), time(20, 0), 720),  # one 12-hour slot
    ],
)
async def test_hours_without_two_slots_skip_bookings_and_seed_the_rest(
    db_session: AsyncSession,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    opening: time,
    closing: time,
    slot: int,
) -> None:
    await seed_base(db_session)
    await db_session.execute(
        update(SystemSettings).values(
            opening_time=opening, closing_time=closing, slot_duration_mins=slot
        )
    )

    with caplog.at_level(logging.WARNING, logger="app.seed"):
        result = await seed_dev(db_session, tmp_path, NOW)

    assert result.bookings_created == 0
    assert result.booking_day is None
    assert result.students_created == 15
    assert "skipped bookings" in caplog.text


async def test_a_missing_court_skips_only_what_uses_it(
    db_session: AsyncSession, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    await seed_base(db_session)
    await seed_sample_courts(db_session)
    # A Super admin renamed one court and closed another before the first dev seed.
    (await _court(db_session, "Table Tennis", "Table 2")).name = "Table Two"
    (await _court(db_session, "Badminton", "Badminton Court 3")).is_active = False
    await db_session.flush()

    with caplog.at_level(logging.WARNING, logger="app.seed"):
        result = await seed_dev(db_session, tmp_path, NOW)

    assert result.blocks_created == 0  # neither the WSP block nor the series
    assert result.bookings_created == 33
    assert (await db_session.scalar(select(AdminBlock.id).limit(1))) is None
    assert "'Table 2'" in caplog.text
    assert "'Badminton Court 3'" in caplog.text


async def test_the_series_skips_dates_a_block_already_covers(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    await seed_base(db_session)
    await seed_sample_courts(db_session)
    table_2 = await _court(db_session, "Table Tennis", "Table 2")
    admin = User(
        email="sonia.mehta@ahduni.edu.in",
        full_name="Sonia Mehta",
        role=Role.SUPER_ADMIN,
        verification_status=VerificationStatus.APPROVED,
    )
    db_session.add(admin)
    await db_session.flush()
    # A Super admin's own block overlaps the series on its first Wednesday only.
    wednesday = TODAY + timedelta(days=2)
    db_session.add(
        AdminBlock(
            venue_id=table_2.id,
            block_date=wednesday,
            start_time=_at(wednesday, 9),
            end_time=_at(wednesday, 10),
            reason="Inter-college match",
            created_by=admin.id,
        )
    )
    await db_session.flush()

    result = await seed_dev(db_session, tmp_path, NOW)

    series = list(
        await db_session.scalars(
            select(AdminBlock).where(AdminBlock.recurrence_group_id.is_not(None))
        )
    )
    assert len(series) == 11
    assert wednesday not in {block.block_date for block in series}
    assert result.blocks_created == 12  # WSP + 11


# --- IST midnight -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "booking_day"),
    [
        (_at(TODAY, 0, 0, 0), TODAY),  # midnight: every slot of today is still ahead
        (_at(TODAY, 23, 59, 59), TODAY + timedelta(days=1)),
        # The same instants given in UTC: 18:30 UTC is already the next IST day.
        (datetime(2026, 12, 13, 18, 30, tzinfo=UTC), TODAY),
        (datetime(2026, 12, 14, 18, 29, 59, tzinfo=UTC), TODAY + timedelta(days=1)),
    ],
)
async def test_dev_seed_at_ist_midnight_keeps_every_rule(
    db_session: AsyncSession, tmp_path: Path, now: datetime, booking_day: date
) -> None:
    await seed_base(db_session)

    result = await seed_dev(db_session, tmp_path, now)

    assert result.booking_day == booking_day
    assert result.bookings_created == 33
    _assert_booking_rules(list(await db_session.scalars(select(Booking))))
    await _assert_dates_are_ist(db_session)


# --- The CLI end to end, committed ------------------------------------------------------------


def _seed_env(monkeypatch: pytest.MonkeyPatch, url: str, storage: Path) -> None:
    for name, value in {
        "APP_ENV": "development",
        "LOG_LEVEL": "INFO",
        "MIGRATION_DATABASE_URL": url,
        "DATABASE_URL": url,
        "ID_CARD_STORAGE_DIR": str(storage),
    }.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def restore_logging() -> Any:
    """main() calls configure_logging(); put the root and uvicorn loggers back afterwards."""
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access")
    saved = [
        (log, log.handlers[:], log.level, log.propagate, log.disabled)
        for log in (logging.getLogger(name) for name in names)
    ]
    yield
    for log, handlers, level, propagate, disabled in saved:
        log.handlers = handlers
        log.setLevel(level)
        log.propagate = propagate
        log.disabled = disabled


@pytest.mark.slow
async def test_cli_dev_seed_commits_logs_counts_only_and_reruns_as_a_no_op(
    committed_db: CommittedDb,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    frozen_time: FreezeTime,
    restore_logging: None,
) -> None:
    frozen_time(NOW)
    url = committed_db.engine.url.render_as_string(hide_password=False)
    storage = tmp_path / "id-cards"
    _seed_env(monkeypatch, url, storage)

    with caplog.at_level(logging.INFO, logger="app.seed"):
        assert await asyncio.to_thread(cli.main, ["--dev"]) == cli.EXIT_OK
    first = caplog.text
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="app.seed"):
        assert await asyncio.to_thread(cli.main, ["--dev"]) == cli.EXIT_OK
    second = caplog.text

    # The production part adds no sports or courts (#152); the sample courts come with --dev.
    assert "base seed: created the settings row" in first
    assert (
        "dev seed: created 6 sports, 9 courts, 8 programmes, 4 staff, 15 students, 28 ID photos"
        in first
    )
    assert "base seed: nothing to do" in second
    assert "dev seed: nothing to do" in second
    for logged in (first, second):
        assert "devseed." not in logged
        assert "Sample" not in logged  # no names
        assert "id-cards" not in logged
    async with committed_db.session() as check:
        assert await check.scalar(text("SELECT count(*) FROM users")) == 19
        assert await check.scalar(text("SELECT count(*) FROM bookings")) == 33
    assert len([path for path in storage.rglob("*") if path.is_file()]) == 28


@pytest.mark.slow
async def test_a_failed_commit_leaves_no_rows_and_no_photo_files(
    committed_db: CommittedDb,
    tmp_path: Path,
) -> None:
    """The commit itself fails (a deferred constraint): rows roll back and the photos go too."""
    engine = committed_db.engine
    url = engine.url.render_as_string(hide_password=False)
    storage = tmp_path / "id-cards"
    # Checked only at COMMIT, so seed_dev() returns normally and only the commit fails.
    probe = "seed_commit_failure_probe"
    async with engine.begin() as conn:
        await conn.execute(
            text(
                f"ALTER TABLE programs ADD CONSTRAINT {probe} UNIQUE (is_active) "
                "DEFERRABLE INITIALLY DEFERRED"
            )
        )
    try:
        with pytest.raises(IntegrityError) as excinfo:
            await cli.run_seed(url, dev=True, storage_dir=storage, now=NOW)
        assert constraint_name(excinfo.value) == probe
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"ALTER TABLE programs DROP CONSTRAINT {probe}"))

    async with committed_db.session() as check:
        for table in ("system_settings", "sports", "programs", "users", "bookings"):
            assert await check.scalar(text(f"SELECT count(*) FROM {table}")) == 0, table  # noqa: S608
    assert [path for path in storage.rglob("*") if path.is_file()] == []
