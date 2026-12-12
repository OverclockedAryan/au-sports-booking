"""Model factories: defaults pass every database CHECK and look like real rows (#21).

Each factory flushes, so PostgreSQL has already run the row's CHECKs, foreign keys and unique
constraints when it returns.
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings_defaults import SETTINGS_DEFAULTS
from app.core.time import IST, today_ist
from app.models import Booking, SystemSettings, User
from app.models.enums import BookingStatus, QuotaScope, Role, VerificationStatus
from app.models.system_settings import SETTINGS_ID
from app.repositories.system_settings import get_system_settings
from app.storage.id_cards import is_valid_relative_path
from tests.conftest import MakeUser
from tests.factories import (
    DEFAULT_BLOCK_REASON,
    DEFAULT_VALIDITY,
    make_block,
    make_booking,
    make_program,
    make_settings,
    make_sport,
    make_staff,
    make_student,
    make_venue,
)
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db

SLOT = datetime(2026, 12, 14, 17, 0, tzinfo=IST)


async def _reload(session: AsyncSession, user: User) -> User:
    """Read the row back from PostgreSQL, not from the identity map."""
    return await session.get_one(User, user.id, populate_existing=True)


# --- Programmes, sports and courts -----------------------------------------------------------


async def test_program_sport_and_venue_defaults(db_session: AsyncSession) -> None:
    program = await make_program(db_session)
    court = await make_venue(db_session)

    assert program.id is not None
    assert (program.duration_years, program.is_active) == (4, True)
    assert (court.capacity, court.is_active) == (4, True)
    sport = await make_sport(db_session)
    assert sport.is_active is True
    assert (sport.daily_quota_override, sport.slot_duration_override) == (None, None)


async def test_names_are_unique_so_factories_can_be_called_repeatedly(
    db_session: AsyncSession,
) -> None:
    sport = await make_sport(db_session)
    courts = [await make_venue(db_session, sport) for _ in range(3)]
    programs = [await make_program(db_session) for _ in range(3)]

    assert {court.sport_id for court in courts} == {sport.id}
    assert len({court.name for court in courts}) == 3
    assert len({program.name for program in programs}) == 3


async def test_keyword_overrides_win(db_session: AsyncSession) -> None:
    sport = await make_sport(db_session, name="Badminton", daily_quota_override=2)
    court = await make_venue(db_session, sport, capacity=1, name="Court 1", is_active=False)

    assert (sport.name, sport.daily_quota_override) == ("Badminton", 2)
    assert (court.name, court.capacity, court.is_active, court.is_whole_court) == (
        "Court 1",
        1,
        False,
        True,
    )


# --- Students and staff ----------------------------------------------------------------------


async def test_default_student_is_approved_onboarded_and_can_book(db_session: AsyncSession) -> None:
    student = await _reload(db_session, await make_student(db_session))

    assert (student.role, student.verification_status) == (
        Role.STUDENT,
        VerificationStatus.APPROVED,
    )
    assert student.verified_until == today_ist() + DEFAULT_VALIDITY
    assert student.onboarding_complete is True
    assert student.id_card_front_path is not None
    assert student.id_card_back_path is not None
    assert is_valid_relative_path(student.id_card_front_path)
    assert is_valid_relative_path(student.id_card_back_path)
    assert student.id_card_front_path != student.id_card_back_path
    assert student.id_card_consent_at is not None
    assert student.id_card_uploaded_at is not None
    assert student.last_sign_in_at is not None
    assert student.email == student.email.lower()
    assert student.email.endswith("@ahduni.edu.in")


@pytest.mark.parametrize(
    ("status", "days_from_today"),
    [
        (VerificationStatus.APPROVED, DEFAULT_VALIDITY.days),
        (VerificationStatus.PENDING, None),
        (VerificationStatus.REVOKED, None),
        (VerificationStatus.EXPIRED, -1),
    ],
)
async def test_every_student_status_passes_the_checks(
    db_session: AsyncSession, status: VerificationStatus, days_from_today: int | None
) -> None:
    for with_id_card in (True, False):
        student = await _reload(
            db_session, await make_student(db_session, status=status, with_id_card=with_id_card)
        )

        assert student.verification_status == status
        expected = None if days_from_today is None else today_ist() + timedelta(days_from_today)
        assert student.verified_until == expected
        assert student.has_id_card is with_id_card
        assert student.onboarding_complete is with_id_card


async def test_student_without_id_card_has_not_onboarded(db_session: AsyncSession) -> None:
    student = await make_student(db_session, status=VerificationStatus.PENDING, with_id_card=False)

    assert student.program_id is None
    assert student.admission_year is None
    assert student.id_card_consent_at is None
    assert student.id_card_uploaded_at is None


async def test_explicit_none_stores_null(db_session: AsyncSession) -> None:
    expired = await _reload(
        db_session,
        await make_student(db_session, status=VerificationStatus.EXPIRED, verified_until=None),
    )
    unfinished = await _reload(
        db_session, await make_student(db_session, program=None, admission_year=None)
    )

    assert expired.verified_until is None
    assert (unfinished.program_id, unfinished.admission_year) == (None, None)
    assert unfinished.has_id_card is True
    assert unfinished.onboarding_complete is False


async def test_approved_student_with_explicit_none_hits_the_expiry_check(
    db_session: AsyncSession, make_user: MakeUser
) -> None:
    async with expect_violation(db_session, "ck_users_approved_student_has_expiry"):
        await make_student(db_session, verified_until=None)
    async with expect_violation(db_session, "ck_users_approved_student_has_expiry"):
        await make_user(verification_status=VerificationStatus.APPROVED, verified_until=None)


async def test_student_keeps_a_given_programme_and_expiry(db_session: AsyncSession) -> None:
    program = await make_program(db_session, name="BTech")
    until = today_ist() + timedelta(days=7)

    student = await make_student(
        db_session, program=program, admission_year=2024, verified_until=until
    )
    pending = await make_student(
        db_session, status=VerificationStatus.PENDING, with_id_card=False, program=program
    )

    assert (student.program_id, student.admission_year, student.verified_until) == (
        program.id,
        2024,
        until,
    )
    assert (pending.program_id, pending.has_id_card) == (program.id, False)


@pytest.mark.parametrize("role", [Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY])
async def test_staff_defaults_pass_the_checks(db_session: AsyncSession, role: Role) -> None:
    staff = await _reload(db_session, await make_staff(db_session, role=role))
    precreated = await _reload(db_session, await make_staff(db_session, role=role, signed_in=False))

    for row in (staff, precreated):
        assert (row.role, row.verification_status, row.verified_until) == (
            role,
            VerificationStatus.APPROVED,
            None,
        )
        assert row.onboarding_complete is True
    assert staff.full_name is not None
    assert staff.last_sign_in_at is not None
    assert (precreated.full_name, precreated.last_sign_in_at) == (None, None)


async def test_make_staff_refuses_the_student_role(db_session: AsyncSession) -> None:
    with pytest.raises(ValueError, match="make_student"):
        await make_staff(db_session, role=Role.STUDENT)


async def test_make_user_delegates_to_the_factories(make_user: MakeUser) -> None:
    student = await make_user(verification_status=VerificationStatus.APPROVED)
    admin = await make_user(role=Role.SUPER_ADMIN)

    assert student.has_id_card is False
    assert student.verified_until == today_ist() + DEFAULT_VALIDITY
    assert admin.last_sign_in_at is not None


# --- Bookings --------------------------------------------------------------------------------


async def test_consecutive_bookings_for_one_slot_get_spots_1_2_3(db_session: AsyncSession) -> None:
    court = await make_venue(db_session, capacity=4)
    students = [await make_student(db_session) for _ in range(3)]

    bookings = [await make_booking(db_session, student, court, SLOT) for student in students]

    assert [booking.spot_no for booking in bookings] == [1, 2, 3]
    other_court = await make_venue(db_session, capacity=4)
    assert (await make_booking(db_session, students[0], other_court, SLOT)).spot_no == 1


async def test_booking_defaults(db_session: AsyncSession) -> None:
    court = await make_venue(db_session)
    student = await make_student(db_session)

    booking = await make_booking(db_session, student, court, SLOT)

    assert booking.status is BookingStatus.CONFIRMED
    assert booking.sport_id == court.sport_id
    assert booking.end_time - booking.start_time == timedelta(hours=1)
    assert booking.booking_date == SLOT.date()
    assert (booking.cancellation_reason, booking.no_show_at) == (None, None)


async def test_booking_date_is_the_ist_date_of_the_start(db_session: AsyncSession) -> None:
    court = await make_venue(db_session)
    student = await make_student(db_session)
    # 19:00 UTC on 11 December is 00:30 IST on 12 December.
    start = datetime.fromisoformat("2026-12-11T19:00:00+00:00")

    booking = await make_booking(db_session, student, court, start)

    assert booking.booking_date.isoformat() == "2026-12-12"


async def test_naive_start_is_refused(db_session: AsyncSession) -> None:
    court = await make_venue(db_session)
    student = await make_student(db_session)

    with pytest.raises(ValueError, match="Naive"):
        await make_booking(db_session, student, court, datetime(2026, 12, 14, 17, 0))  # noqa: DTZ001


async def test_freed_spot_is_reused(db_session: AsyncSession) -> None:
    court = await make_venue(db_session, capacity=2)
    first, second, third = [await make_student(db_session) for _ in range(3)]
    cancelled = await make_booking(db_session, first, court, SLOT)
    await make_booking(db_session, second, court, SLOT)

    cancelled.status = BookingStatus.CANCELLED_BY_USER
    await db_session.flush()

    assert (await make_booking(db_session, third, court, SLOT)).spot_no == 1


async def test_full_slot_raises_unless_a_spot_is_given(db_session: AsyncSession) -> None:
    court = await make_venue(db_session, capacity=1)
    first, second = [await make_student(db_session) for _ in range(2)]
    await make_booking(db_session, first, court, SLOT)

    with pytest.raises(ValueError, match="spot_no"):
        await make_booking(db_session, second, court, SLOT)
    # Kept from before a capacity cut: a higher spot number than the capacity.
    assert (await make_booking(db_session, second, court, SLOT, spot_no=2)).spot_no == 2


@pytest.mark.parametrize("status", list(BookingStatus))
async def test_every_booking_status_passes_the_checks(
    db_session: AsyncSession, status: BookingStatus
) -> None:
    court = await make_venue(db_session, capacity=1)
    student = await make_student(db_session)

    booking = await make_booking(db_session, student, court, SLOT, status=status)

    assert booking.status is status
    assert (booking.no_show_at is not None) is (status is BookingStatus.NO_SHOW)
    if status is BookingStatus.CANCELLED_BY_ADMIN:
        assert booking.cancellation_reason
    stored = await db_session.scalar(select(func.count()).select_from(Booking))
    assert stored == 1


# --- Blocks ----------------------------------------------------------------------------------


async def test_block_defaults(db_session: AsyncSession) -> None:
    court = await make_venue(db_session)

    block = await make_block(db_session, court, SLOT, SLOT + timedelta(minutes=90))

    assert block.reason == DEFAULT_BLOCK_REASON
    assert block.block_date == SLOT.date()
    assert block.recurrence_group_id is None
    creator = await db_session.get_one(User, block.created_by)
    assert creator.role is Role.SUPER_ADMIN


async def test_touching_blocks_on_one_court_are_fine(db_session: AsyncSession) -> None:
    court = await make_venue(db_session)
    admin = await make_staff(db_session)

    await make_block(db_session, court, SLOT, SLOT + timedelta(hours=1), created_by=admin)
    later = await make_block(
        db_session, court, SLOT + timedelta(hours=1), SLOT + timedelta(hours=2), created_by=admin
    )

    assert later.created_by == admin.id


# --- Settings --------------------------------------------------------------------------------


async def test_make_settings_creates_the_singleton_with_defaults(db_session: AsyncSession) -> None:
    settings = await make_settings(db_session)

    assert settings.id == SETTINGS_ID
    stored = await get_system_settings(db_session)
    assert {key: getattr(stored, key) for key in SETTINGS_DEFAULTS} == dict(SETTINGS_DEFAULTS)


async def test_make_settings_applies_overrides_and_resets_earlier_ones(
    db_session: AsyncSession,
) -> None:
    await make_settings(db_session, walk_in_cutoff_mins=5, quota_scope=QuotaScope.PER_COURT)
    first = await get_system_settings(db_session)
    assert (first.walk_in_cutoff_mins, first.quota_scope) == (5, QuotaScope.PER_COURT)

    await make_settings(db_session, verification_validity_months=6)
    second = await get_system_settings(db_session)

    assert second.verification_validity_months == 6
    assert second.walk_in_cutoff_mins == SETTINGS_DEFAULTS["walk_in_cutoff_mins"]
    assert second.quota_scope == QuotaScope.PER_SPORT
    rows = await db_session.scalar(select(func.count()).select_from(SystemSettings))
    assert rows == 1


async def test_make_settings_refuses_unknown_names(db_session: AsyncSession) -> None:
    with pytest.raises(TypeError, match="walk_in_cutoff"):
        await make_settings(db_session, walk_in_cutoff=5)
