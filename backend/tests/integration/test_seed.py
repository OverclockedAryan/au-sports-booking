"""Base and dev seed against the migrated database (#20, #152).

Expected rows are written out from issues #20 and #152 and database.md (Seed Data), not imported
from the seed, so a change to the seed has to change these tests too. ``NOW`` is a Monday
afternoon.
"""

import asyncio
import os
import re
import stat
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.settings_defaults import SETTINGS_DEFAULTS
from app.core.time import IST, to_ist
from app.models import AdminBlock, AuditLog, Booking, EmailOutbox, Program, Sport, User, Venue
from app.models.enums import (
    AuditAction,
    AuditTarget,
    BookingStatus,
    RejectionCode,
    Role,
    VerificationStatus,
)
from app.models.system_settings import SystemSettings
from app.seed.base import BaseSeedResult, seed_base
from app.seed.dev import DevSeedResult, SampleCourtsResult, seed_dev, seed_sample_courts
from app.storage.id_cards import resolve
from tests.conftest import BACKEND_DIR, db_test_url, truncate_all_tables

pytestmark = pytest.mark.db

NOW = datetime(2026, 12, 14, 14, 20, tzinfo=IST)  # Monday
TODAY = NOW.date()

# The dev seed's sample courts (database.md): 3 + 2 + 1 + 1 + 1 + 1 = 9. The production seed has
# none (#152): a Super admin enters the real courts, each a whole court (#61).
EXPECTED_SAMPLE_COURTS = {
    ("Badminton", "Badminton Court 1"): 4,
    ("Badminton", "Badminton Court 2"): 4,
    ("Badminton", "Badminton Court 3"): 4,
    ("Table Tennis", "Table 1"): 2,
    ("Table Tennis", "Table 2"): 2,
    ("Tennis", "Tennis Court"): 1,
    ("Basketball", "Basketball Court"): 1,
    ("Football", "Football Ground"): 1,
    ("Hockey", "Hockey Ground"): 1,
}
# Names and the active flag only: programmes have no length (ADR-012, #148).
EXPECTED_PROGRAMS = {
    "BTech": True,
    "BSc": True,
    "BA": True,
    "BBA": True,
    "IMBA": True,
    "IMBTech": True,
    "Integrated MSc Life Sciences": True,
    "Old Programme (inactive)": False,
}
EXPECTED_STAFF = {
    "devseed.superadmin@ahduni.edu.in": Role.SUPER_ADMIN,
    "devseed.superadmin2@ahduni.edu.in": Role.SUPER_ADMIN,
    "devseed.reception@ahduni.edu.in": Role.RECEPTION_ADMIN,
    "devseed.viewonly@ahduni.edu.in": Role.VIEW_ONLY,
}
SUPER_ADMIN = "devseed.superadmin@ahduni.edu.in"
RECEPTION_ADMIN = "devseed.reception@ahduni.edu.in"
# Row bookkeeping, not settings.
BOOKKEEPING = {"id", "updated_by", "updated_at"}
COUNTED_TABLES = (
    "system_settings",
    "programs",
    "sports",
    "venues",
    "users",
    "bookings",
    "admin_blocks",
    "audit_logs",
    "email_outbox",
)


def _student(number: int) -> str:
    return f"devseed.student{number:02d}@ahduni.edu.in"


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=IST)


async def _counts(session: AsyncSession) -> dict[str, int]:
    counts: dict[str, int] = {}
    for table in COUNTED_TABLES:
        counts[table] = (
            await session.execute(text(f"SELECT count(*) FROM {table}"))  # noqa: S608
        ).scalar_one()
    return counts


async def _courts(session: AsyncSession) -> dict[tuple[str, str], Venue]:
    rows = await session.execute(
        select(Sport.name, Venue).join_from(Sport, Venue, Venue.sport_id == Sport.id)
    )
    return {(sport, venue.name): venue for sport, venue in rows}


async def _users(session: AsyncSession) -> dict[str, User]:
    return {user.email: user for user in await session.scalars(select(User))}


async def _rows(session: AsyncSession, table: str) -> list[dict[str, Any]]:
    result = await session.execute(text(f"SELECT * FROM {table} ORDER BY 1"))  # noqa: S608
    return [dict(row) for row in result.mappings()]


def _assert_booking_rules(bookings: list[Booking]) -> None:
    """One spot per student per slot, never two bookings at once, one per sport per day."""
    by_player: dict[Any, list[Booking]] = {}
    for booking in bookings:
        by_player.setdefault(booking.user_id, []).append(booking)
    for own in by_player.values():
        for index, first in enumerate(own):
            for second in own[index + 1 :]:
                assert not (
                    first.start_time < second.end_time and second.start_time < first.end_time
                ), (first.id, second.id)
    # The default quota: CONFIRMED and NO_SHOW count, one per student per sport per day.
    counted = Counter(
        (b.user_id, b.sport_id, b.booking_date)
        for b in bookings
        if b.status in (BookingStatus.CONFIRMED, BookingStatus.NO_SHOW)
    )
    assert max(counted.values()) == 1


def _webp_files(root: Path) -> list[Path]:
    return sorted(path.resolve() for path in root.rglob("*.webp"))


def _check_photo_files(root: Path, stored: list[str]) -> None:
    """Exactly the stored paths exist under ``root``, as private WebP files."""
    assert sorted(path.resolve() for path in root.rglob("*") if path.is_file()) == sorted(
        resolve(rel_path, root) for rel_path in stored
    )
    for rel_path in stored:
        path = resolve(rel_path, root)
        with Image.open(BytesIO(path.read_bytes())) as image:
            assert image.format == "WEBP"
        if os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


# --- Base seed ---------------------------------------------------------------------------


async def test_base_seed_on_an_empty_database(db_session: AsyncSession) -> None:
    result = await seed_base(db_session)

    assert result == BaseSeedResult(settings_created=True)
    assert result.changed
    settings = await _rows(db_session, "system_settings")
    assert len(settings) == 1
    assert {k: v for k, v in settings[0].items() if k not in BOOKKEEPING} == SETTINGS_DEFAULTS
    assert settings[0]["no_show_after_mins"] == 10
    assert settings[0]["id_approver_roles"] == ["super_admin", "reception_admin"]
    # Everyone renews every 6 months (ADR-012): the seed's row has the period, never NULL.
    assert settings[0]["verification_validity_months"] == 6
    # The settings row only: no placeholder sports or courts (#152), no programmes, no users.
    counts = await _counts(db_session)
    assert counts == {table: int(table == "system_settings") for table in COUNTED_TABLES}


async def test_a_second_base_seed_changes_nothing(db_session: AsyncSession) -> None:
    await seed_base(db_session)
    before = {table: await _rows(db_session, table) for table in COUNTED_TABLES}

    result = await seed_base(db_session)

    assert result == BaseSeedResult(settings_created=False)
    assert not result.changed
    assert {table: await _rows(db_session, table) for table in COUNTED_TABLES} == before


async def test_a_rerun_keeps_super_admin_edits(db_session: AsyncSession) -> None:
    await seed_base(db_session)
    await db_session.execute(update(SystemSettings).values(default_daily_quota=2))
    await db_session.flush()

    result = await seed_base(db_session)

    assert not result.changed
    db_session.expire_all()
    assert (await db_session.scalar(select(SystemSettings.default_daily_quota))) == 2


async def test_base_seed_leaves_super_admin_courts_alone(db_session: AsyncSession) -> None:
    # A Super admin added the first real sport and court; the court got no capacity (#152).
    squash = Sport(name="Squash", is_active=True)
    db_session.add(squash)
    await db_session.flush()
    db_session.add(Venue(sport_id=squash.id, name="Squash Court A"))
    await db_session.flush()

    result = await seed_base(db_session)

    assert result == BaseSeedResult(settings_created=True)
    assert [sport.name for sport in await db_session.scalars(select(Sport))] == ["Squash"]
    courts = await _courts(db_session)
    assert list(courts) == [("Squash", "Squash Court A")]
    assert courts["Squash", "Squash Court A"].capacity == 1
    assert courts["Squash", "Squash Court A"].is_whole_court


# --- Dev seed -------------------------------------------------------------------------------


@pytest.fixture
async def seeded(db_session: AsyncSession, tmp_path: Path) -> DevSeedResult:
    await seed_base(db_session)
    return await seed_dev(db_session, tmp_path, NOW)


async def test_dev_seed_reports_what_it_created(seeded: DevSeedResult, tmp_path: Path) -> None:
    assert seeded.sports_created == 6
    assert seeded.courts_created == len(EXPECTED_SAMPLE_COURTS) == 9
    assert seeded.programs_created == 8
    assert seeded.staff_created == 4
    assert seeded.students_created == 15
    assert seeded.photos_written == 28  # 14 students with photos, front and back
    assert seeded.blocks_created == 13  # WSP + 12 Mon/Wed/Fri dates in 4 weeks
    assert seeded.bookings_created == 33  # 7 + 1 + 2 + 2 today, 3 on each of 7 earlier days
    assert seeded.audit_logs_created == 10  # 7 ID approvals, 2 blocks, 1 no-show
    assert seeded.booking_day == TODAY
    assert sorted(seeded.written_files) == _webp_files(tmp_path)
    assert len(seeded.written_files) == 28


async def test_dev_sample_courts(seeded: DevSeedResult, db_session: AsyncSession) -> None:
    courts = await _courts(db_session)

    assert {key: venue.capacity for key, venue in courts.items()} == EXPECTED_SAMPLE_COURTS
    assert all(venue.is_active for venue in courts.values())
    sports = list(await db_session.scalars(select(Sport)))
    assert {sport.name for sport in sports} == {sport for sport, _ in EXPECTED_SAMPLE_COURTS}
    assert all(sport.is_active for sport in sports)
    assert all(
        sport.daily_quota_override is None and sport.slot_duration_override is None
        for sport in sports
    )


async def test_a_dev_rerun_keeps_super_admin_court_edits(
    seeded: DevSeedResult, db_session: AsyncSession, tmp_path: Path
) -> None:
    courts = await _courts(db_session)
    courts["Badminton", "Badminton Court 1"].name = "Main Hall Court"
    courts["Table Tennis", "Table 1"].capacity = 6
    courts["Tennis", "Tennis Court"].is_active = False
    await db_session.flush()

    again = await seed_dev(db_session, tmp_path, NOW)

    assert again.sports_created == again.courts_created == 0
    db_session.expire_all()
    courts = await _courts(db_session)
    assert len(courts) == len(EXPECTED_SAMPLE_COURTS)
    assert ("Badminton", "Badminton Court 1") not in courts
    assert courts["Badminton", "Main Hall Court"].capacity == 4
    assert courts["Table Tennis", "Table 1"].capacity == 6
    assert not courts["Tennis", "Tennis Court"].is_active
    assert (await _counts(db_session))["sports"] == 6


async def test_sample_courts_are_added_once(db_session: AsyncSession) -> None:
    first = await seed_sample_courts(db_session)
    second = await seed_sample_courts(db_session)

    assert first == SampleCourtsResult(sports_created=6, courts_created=9)
    assert second == SampleCourtsResult(sports_created=0, courts_created=0)
    assert (await _counts(db_session))["venues"] == 9


async def test_no_sample_courts_once_any_sport_exists(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    await seed_base(db_session)
    db_session.add(Sport(name="Squash", is_active=True))
    await db_session.flush()

    result = await seed_dev(db_session, tmp_path, NOW)

    assert result.sports_created == result.courts_created == 0
    assert [sport.name for sport in await db_session.scalars(select(Sport))] == ["Squash"]
    counts = await _counts(db_session)
    assert counts["venues"] == 0
    # No sample courts: the bookings and blocks on them are skipped, the rest is still added.
    assert counts["bookings"] == counts["admin_blocks"] == 0
    assert result.students_created == 15
    assert result.programs_created == 8


async def test_dev_programmes(seeded: DevSeedResult, db_session: AsyncSession) -> None:
    programs = {
        program.name: program.is_active for program in await db_session.scalars(select(Program))
    }

    assert programs == EXPECTED_PROGRAMS


async def test_dev_staff(seeded: DevSeedResult, db_session: AsyncSession) -> None:
    users = await _users(db_session)
    staff = {email: user for email, user in users.items() if user.role is not Role.STUDENT}

    assert {email: user.role for email, user in staff.items()} == EXPECTED_STAFF
    for user in staff.values():
        assert user.verification_status is VerificationStatus.APPROVED
        assert user.verified_until is None
    assert users[SUPER_ADMIN].full_name
    assert users[SUPER_ADMIN].last_sign_in_at is not None
    # Pre-created on Staff & roles: never signed in.
    assert users["devseed.superadmin2@ahduni.edu.in"].full_name is None
    assert users["devseed.superadmin2@ahduni.edu.in"].last_sign_in_at is None


async def test_dev_students(seeded: DevSeedResult, db_session: AsyncSession) -> None:
    users = await _users(db_session)
    students = {email: user for email, user in users.items() if user.role is Role.STUDENT}
    super_admin = users[SUPER_ADMIN]

    assert set(students) == {_student(number) for number in range(1, 16)}
    assert Counter(user.verification_status for user in students.values()) == {
        VerificationStatus.PENDING: 6,
        VerificationStatus.APPROVED: 7,
        VerificationStatus.REVOKED: 1,
        VerificationStatus.EXPIRED: 1,
    }
    # The ID checks queue: PENDING with both photos.
    waiting = [
        user
        for user in students.values()
        if user.verification_status is VerificationStatus.PENDING and user.has_id_card
    ]
    assert len(waiting) == 5
    # One of them is a re-upload after a rejection: the last rejection is kept.
    (reupload,) = [user for user in waiting if user.rejected_at is not None]
    assert reupload.rejection_code is not None
    assert reupload.rejected_by is not None
    assert reupload.rejected_at is not None
    assert reupload.id_card_uploaded_at is not None
    assert reupload.id_card_uploaded_at > reupload.rejected_at

    approved = [
        user
        for user in students.values()
        if user.verification_status is VerificationStatus.APPROVED
    ]
    assert sorted(user.verified_until for user in approved if user.verified_until) == [
        TODAY + timedelta(days=20),
        *[TODAY + timedelta(days=120)] * 6,
    ]
    assert all(user.approved_by == super_admin.id for user in approved)
    assert all(user.approved_at is not None for user in approved)

    (revoked,) = [
        user for user in students.values() if user.verification_status is VerificationStatus.REVOKED
    ]
    assert revoked.rejection_code is RejectionCode.PHOTO_UNCLEAR
    assert revoked.rejection_message
    assert revoked.rejected_at is not None
    assert revoked.rejected_by is not None

    (expired,) = [
        user for user in students.values() if user.verification_status is VerificationStatus.EXPIRED
    ]
    assert expired.verified_until == TODAY - timedelta(days=1)

    not_started = [user for user in students.values() if not user.onboarding_complete]
    assert len(not_started) == 1
    (fresh,) = not_started
    assert fresh.verification_status is VerificationStatus.PENDING
    assert fresh.program_id is None
    assert fresh.admission_year is None
    assert fresh.id_card_consent_at is None
    assert not fresh.has_id_card

    for user in students.values():
        assert user.full_name
        assert user.last_sign_in_at is not None
        if user is not fresh:
            assert user.onboarding_complete
            assert user.id_card_consent_at is not None
            # Admitted no later than they joined, and so before any approval.
            assert user.admission_year is not None
            assert user.admission_year <= to_ist(user.created_at).year
            if user.approved_at is not None:
                assert user.admission_year <= to_ist(user.approved_at).year


async def test_every_dev_account_is_a_devseed_address(
    seeded: DevSeedResult, db_session: AsyncSession
) -> None:
    emails = list(await db_session.scalars(select(User.email)))

    assert len(emails) == 19
    assert all(re.fullmatch(r"devseed\.[a-z0-9]+@ahduni\.edu\.in", email) for email in emails)


async def test_placeholder_photos_exist_at_their_stored_paths(
    seeded: DevSeedResult, db_session: AsyncSession, tmp_path: Path
) -> None:
    users = [user for user in (await _users(db_session)).values() if user.has_id_card]
    stored = [
        path
        for user in users
        for path in (user.id_card_front_path, user.id_card_back_path)
        if path is not None
    ]

    assert len(users) == 14
    assert len(set(stored)) == 28
    _check_photo_files(tmp_path, stored)


async def _bookings_at(session: AsyncSession, court: Venue, start: datetime) -> list[Booking]:
    return list(
        await session.scalars(
            select(Booking)
            .where(Booking.venue_id == court.id, Booking.start_time == start)
            .order_by(Booking.spot_no)
        )
    )


async def test_dev_bookings_around_now(seeded: DevSeedResult, db_session: AsyncSession) -> None:
    courts = await _courts(db_session)
    users = await _users(db_session)
    court_1 = courts["Badminton", "Badminton Court 1"]
    court_2 = courts["Badminton", "Badminton Court 2"]
    table_1 = courts["Table Tennis", "Table 1"]

    # Badminton Court 1: 3 of 4 spots at 15:00, all 4 at 16:00.
    three = await _bookings_at(db_session, court_1, _at(TODAY, 15))
    assert [(b.spot_no, b.status) for b in three] == [
        (spot, BookingStatus.CONFIRMED) for spot in (1, 2, 3)
    ]
    full = await _bookings_at(db_session, court_1, _at(TODAY, 16))
    assert [(b.spot_no, b.status) for b in full] == [
        (spot, BookingStatus.CONFIRMED) for spot in (1, 2, 3, 4)
    ]
    # Table 1: 1 of 2 at 15:00.
    one = await _bookings_at(db_session, table_1, _at(TODAY, 15))
    assert [(b.spot_no, b.status) for b in one] == [(1, BookingStatus.CONFIRMED)]

    # 14:00 started 20 minutes ago: one no-show marked by the reception admin, one played.
    started = await _bookings_at(db_session, table_1, _at(TODAY, 14))
    assert Counter(b.status for b in started) == {
        BookingStatus.NO_SHOW: 1,
        BookingStatus.CONFIRMED: 1,
    }
    (no_show,) = [b for b in started if b.status is BookingStatus.NO_SHOW]
    assert no_show.no_show_at == _at(TODAY, 14, 10)
    assert no_show.no_show_by == users[RECEPTION_ADMIN].id

    # 13:00-14:00 has ended: one self-cancel and one staff cancel with a reason.
    ended = await _bookings_at(db_session, court_2, _at(TODAY, 13))
    assert {b.status for b in ended} == {
        BookingStatus.CANCELLED_BY_USER,
        BookingStatus.CANCELLED_BY_ADMIN,
    }
    assert all(b.end_time <= NOW for b in ended)
    (staff_cancel,) = [b for b in ended if b.status is BookingStatus.CANCELLED_BY_ADMIN]
    assert staff_cancel.cancellation_reason


async def test_dev_booking_history(seeded: DevSeedResult, db_session: AsyncSession) -> None:
    rows = await db_session.execute(
        select(Booking.booking_date, func.count())
        .where(Booking.booking_date < TODAY)
        .group_by(Booking.booking_date)
    )
    per_day = {booking_date: count for booking_date, count in rows}

    assert per_day == {TODAY - timedelta(days=days): 3 for days in range(1, 8)}


async def test_every_dev_booking_is_consistent(
    seeded: DevSeedResult, db_session: AsyncSession
) -> None:
    bookings = list(await db_session.scalars(select(Booking)))
    users = {user.id: user for user in await db_session.scalars(select(User))}
    venues = {venue.id: venue for venue in await db_session.scalars(select(Venue))}

    assert len(bookings) == 33
    for booking in bookings:
        player = users[booking.user_id]
        venue = venues[booking.venue_id]
        assert booking.booking_date == to_ist(booking.start_time).date()
        assert booking.sport_id == venue.sport_id
        assert 1 <= booking.spot_no <= venue.capacity
        assert player.role is Role.STUDENT
        assert player.verification_status is VerificationStatus.APPROVED
        assert player.verified_until is not None
        assert booking.booking_date <= player.verified_until
    _assert_booking_rules(bookings)
    confirmed = [b for b in bookings if b.status is BookingStatus.CONFIRMED]
    # One spot per student per slot, and no shared spot (the two partial unique indexes).
    assert len({(b.venue_id, b.start_time, b.user_id) for b in confirmed}) == len(confirmed)
    assert len({(b.venue_id, b.start_time, b.spot_no) for b in confirmed}) == len(confirmed)
    # Spots are the lowest free ones: 1..n in every slot.
    by_slot = Counter((b.venue_id, b.start_time) for b in bookings)
    for (venue_id, start), taken in by_slot.items():
        spots = sorted(
            b.spot_no for b in bookings if b.venue_id == venue_id and b.start_time == start
        )
        assert spots == list(range(1, taken + 1))

    inside_blocks = await db_session.scalar(
        select(func.count())
        .select_from(Booking)
        .join(
            AdminBlock,
            (AdminBlock.venue_id == Booking.venue_id)
            & (AdminBlock.start_time < Booking.end_time)
            & (AdminBlock.end_time > Booking.start_time),
        )
    )
    assert inside_blocks == 0


async def test_dev_blocks(seeded: DevSeedResult, db_session: AsyncSession) -> None:
    courts = await _courts(db_session)
    users = await _users(db_session)
    blocks = list(await db_session.scalars(select(AdminBlock).order_by(AdminBlock.start_time)))

    wsp = [block for block in blocks if block.recurrence_group_id is None]
    assert [(b.venue_id, b.block_date, b.start_time, b.end_time, b.reason) for b in wsp] == [
        (
            courts["Badminton", "Badminton Court 3"].id,
            TODAY,
            _at(TODAY, 16),
            _at(TODAY, 17, 30),
            "WSP",
        )
    ]

    series = [block for block in blocks if block.recurrence_group_id is not None]
    expected_days = [
        TODAY + timedelta(days=offset)
        for offset in range(28)
        if (TODAY + timedelta(days=offset)).weekday() in (0, 2, 4)
    ]
    assert len(expected_days) == 12
    assert [block.block_date for block in series] == expected_days
    assert len({block.recurrence_group_id for block in series}) == 1
    for block in series:
        assert block.venue_id == courts["Table Tennis", "Table 2"].id
        assert block.start_time == _at(block.block_date, 8)
        assert block.end_time == _at(block.block_date, 9, 30)
        assert block.reason == "Team practice"
    assert all(block.created_by == users[SUPER_ADMIN].id for block in blocks)


async def test_dev_audit_rows_and_no_emails(
    seeded: DevSeedResult, db_session: AsyncSession
) -> None:
    users = await _users(db_session)
    rows = list(await db_session.scalars(select(AuditLog)))

    assert Counter((row.action_type, row.target_type) for row in rows) == {
        (AuditAction.ID_APPROVED.value, AuditTarget.USER.value): 7,
        (AuditAction.BLOCK_CREATED.value, AuditTarget.ADMIN_BLOCK.value): 1,
        (AuditAction.BLOCK_CREATED.value, AuditTarget.BLOCK_SERIES.value): 1,
        (AuditAction.BOOKING_NO_SHOW.value, AuditTarget.BOOKING.value): 1,
    }
    for row in rows:
        expected_actor = (
            RECEPTION_ADMIN if row.action_type == AuditAction.BOOKING_NO_SHOW else SUPER_ADMIN
        )
        assert row.actor_id == users[expected_actor].id
        assert "id_card" not in str(row.details)
        assert "@" not in str(row.details)
    assert await db_session.scalar(select(func.count()).select_from(EmailOutbox)) == 0


async def test_every_seeded_row_passes_every_check(
    seeded: DevSeedResult, db_session: AsyncSession
) -> None:
    # The CHECKs are not deferrable, so the inserts already passed them; this re-evaluates every
    # CHECK constraint in the schema against every row to make that explicit.
    checks = (
        await db_session.execute(
            text(
                "SELECT conrelid::regclass::text AS table_name, conname, "
                "pg_get_constraintdef(oid) AS definition FROM pg_constraint "
                "WHERE contype = 'c' AND connamespace = 'public'::regnamespace"
            )
        )
    ).all()

    # programs has no CHECK since ADR-012 dropped the programme length (#148).
    assert {row.table_name for row in checks} >= {
        "system_settings",
        "sports",
        "venues",
        "users",
        "bookings",
        "admin_blocks",
        "email_outbox",
    }
    for table_name, name, definition in checks:
        match = re.fullmatch(r"CHECK \((.*)\)", definition, flags=re.DOTALL)
        assert match, definition
        violations = await db_session.scalar(
            text(f"SELECT count(*) FROM {table_name} WHERE NOT ({match[1]})")  # noqa: S608
        )
        assert violations == 0, name


async def test_a_second_dev_seed_creates_no_duplicates(
    seeded: DevSeedResult, db_session: AsyncSession, tmp_path: Path
) -> None:
    before = await _counts(db_session)
    files_before = _webp_files(tmp_path)

    again = await seed_dev(db_session, tmp_path, NOW)
    base_again = await seed_base(db_session)

    assert not again.changed
    assert not base_again.changed
    assert again.written_files == []
    assert await _counts(db_session) == before
    assert _webp_files(tmp_path) == files_before


async def test_a_dev_seed_on_the_next_day_adds_that_day_only(
    seeded: DevSeedResult, db_session: AsyncSession, tmp_path: Path
) -> None:
    tomorrow = TODAY + timedelta(days=1)

    later = await seed_dev(db_session, tmp_path, _at(tomorrow, 10, 20))

    # Earlier dates already have dev bookings; the series is still running.
    assert later.booking_day == tomorrow
    assert later.bookings_created == 12
    assert later.blocks_created == 1  # that day's WSP block
    assert later.audit_logs_created == 2  # its BLOCK_CREATED and the new no-show
    assert later.students_created == later.staff_created == later.programs_created == 0
    bookings = list(await db_session.scalars(select(Booking)))
    _assert_booking_rules(bookings)
    assert Counter(b.booking_date for b in bookings)[tomorrow] == 12


async def test_late_in_the_day_upcoming_bookings_use_tomorrow(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    await seed_base(db_session)

    result = await seed_dev(db_session, tmp_path, _at(TODAY, 19, 5))

    tomorrow = TODAY + timedelta(days=1)
    assert result.booking_day == tomorrow
    court_1 = (await _courts(db_session))["Badminton", "Badminton Court 1"]
    assert len(await _bookings_at(db_session, court_1, _at(tomorrow, 8))) == 3
    assert len(await _bookings_at(db_session, court_1, _at(tomorrow, 9))) == 4


@pytest.mark.parametrize(
    ("hour", "minute"),
    [
        (7, 0),  # before opening: the no-show and cancellations are in yesterday's last slot
        (8, 30),  # the no-show is today, the cancellations yesterday
        (15, 5),  # the no-show and the cancellations share the 14:00 slot
        (19, 5),  # upcoming bookings tomorrow
    ],
)
async def test_every_run_time_keeps_the_booking_rules(
    db_session: AsyncSession, tmp_path: Path, hour: int, minute: int
) -> None:
    await seed_base(db_session)

    result = await seed_dev(db_session, tmp_path, _at(TODAY, hour, minute))

    assert result.bookings_created == 33
    _assert_booking_rules(list(await db_session.scalars(select(Booking))))


async def test_no_block_is_placed_over_an_existing_booking(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    await seed_base(db_session)
    await seed_sample_courts(db_session)
    court_3 = (await _courts(db_session))["Badminton", "Badminton Court 3"]
    player = User(
        email="someone@ahduni.edu.in",
        full_name="Someone",
        role=Role.STUDENT,
        verification_status=VerificationStatus.APPROVED,
        verified_until=TODAY + timedelta(days=30),
    )
    db_session.add(player)
    await db_session.flush()
    db_session.add(
        Booking(
            user_id=player.id,
            venue_id=court_3.id,
            sport_id=court_3.sport_id,
            booking_date=TODAY,
            start_time=_at(TODAY, 16),
            end_time=_at(TODAY, 17),
            spot_no=1,
        )
    )
    await db_session.flush()

    result = await seed_dev(db_session, tmp_path, NOW)

    # The seed never cancels anything, so the WSP block is left out; the series still goes in.
    assert result.blocks_created == 12
    blocks_on_court_3 = await db_session.scalar(
        select(func.count()).select_from(AdminBlock).where(AdminBlock.venue_id == court_3.id)
    )
    assert blocks_on_court_3 == 0


async def test_a_rerun_restores_a_missing_photo_file(
    seeded: DevSeedResult, db_session: AsyncSession, tmp_path: Path
) -> None:
    lost = seeded.written_files[0]
    lost.unlink()
    before = await _counts(db_session)

    again = await seed_dev(db_session, tmp_path, NOW)

    assert again.photos_written == 1
    assert again.written_files == [lost]
    assert lost.is_file()
    assert await _counts(db_session) == before


async def test_photos_are_removed_when_the_dev_seed_fails(
    db_session: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_base(db_session)

    async def broken(*_args: object) -> None:
        raise RuntimeError("simulated failure after the photos were written")

    monkeypatch.setattr("app.seed.dev._ensure_blocks", broken)

    with pytest.raises(RuntimeError, match="simulated failure"):
        await seed_dev(db_session, tmp_path, NOW)
    assert _webp_files(tmp_path) == []
    await db_session.rollback()


# --- The CLI in production -------------------------------------------------------------------


async def test_dev_seed_in_production_exits_2_and_writes_nothing(
    migrated_engine: AsyncEngine, tmp_path: Path
) -> None:
    env = {
        **os.environ,
        "APP_ENV": "production",
        "MIGRATION_DATABASE_URL": db_test_url(),
        "DATABASE_URL": db_test_url(),
        "ID_CARD_STORAGE_DIR": str(tmp_path),
    }
    result = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "app.seed", "--dev"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    try:
        assert result.returncode == 2, result.stdout + result.stderr
        assert "--dev needs APP_ENV set to development or test (got production)" in result.stdout
        async with migrated_engine.connect() as conn:
            for table in COUNTED_TABLES:
                count = (
                    await conn.execute(text(f"SELECT count(*) FROM {table}"))  # noqa: S608
                ).scalar_one()
                assert count == 0, table
        assert _webp_files(tmp_path) == []
    finally:
        if result.returncode != 2:
            # The guard failed and may have committed rows: keep the shared test database empty
            # for the other tests (TRUNCATE skips the audit_logs row trigger).
            async with migrated_engine.begin() as conn:
                await conn.execute(text(f"TRUNCATE {', '.join(COUNTED_TABLES)} CASCADE"))


def _run_seed_cli(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603  (fixed interpreter and module; args from the tests)
        [sys.executable, "-m", "app.seed", *args],
        cwd=BACKEND_DIR,
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


async def test_production_seed_creates_the_settings_row_only(
    migrated_engine: AsyncEngine, tmp_path: Path
) -> None:
    # #152's acceptance check, end to end: a fresh production database has no sports or courts
    # until a Super admin adds them, and a second run (every deploy) adds none either.
    env = {
        "APP_ENV": "production",
        "LOG_LEVEL": "INFO",
        "MIGRATION_DATABASE_URL": db_test_url(),
        "DATABASE_URL": db_test_url(),
        "ID_CARD_STORAGE_DIR": str(tmp_path),
    }
    try:
        first = await asyncio.to_thread(_run_seed_cli, **env)
        second = await asyncio.to_thread(_run_seed_cli, **env)

        assert first.returncode == 0, first.stdout + first.stderr
        assert "base seed: created the settings row" in first.stdout
        assert second.returncode == 0, second.stdout + second.stderr
        assert "base seed: nothing to do" in second.stdout
        assert "dev seed" not in first.stdout + second.stdout
        async with migrated_engine.connect() as conn:
            for table in COUNTED_TABLES:
                count = (
                    await conn.execute(text(f"SELECT count(*) FROM {table}"))  # noqa: S608
                ).scalar_one()
                assert count == int(table == "system_settings"), table
        assert _webp_files(tmp_path) == []
    finally:
        # The CLI commits: keep the shared test database empty for the other tests.
        await truncate_all_tables(migrated_engine)
