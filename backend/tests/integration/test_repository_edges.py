"""Repository reads at their edges: IST midnight, UTC inputs, boundary values and odd inputs.

``test_booking_repository.py`` and ``test_admin_blocks_repository.py`` cover the usual cases;
these pin the corners an attacker or a clock would reach first.
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST
from app.models.enums import AuditAction, AuditTarget, BookingStatus, Role, VerificationStatus
from app.repositories import admin_blocks, id_photos, programs
from app.repositories.bookings import count_confirmed_overlapping, taken_spot_numbers
from app.services.audit import AuditEntry, record_audit_batch
from tests.factories import (
    make_block,
    make_booking,
    make_program,
    make_staff,
    make_student,
    make_venue,
)
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db

MONDAY = date(2026, 12, 14)
TUESDAY = MONDAY + timedelta(days=1)


def _ist(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=IST)


# --- IST midnight and time zones ------------------------------------------------------------


async def test_a_block_across_ist_midnight_is_dated_by_its_start(db_session: AsyncSession) -> None:
    court = await make_venue(db_session)
    late = await make_block(db_session, court, _ist(MONDAY, 23, 30), _ist(TUESDAY, 0, 30))

    assert late.block_date == MONDAY
    # list_for_day() reads the stored IST date...
    assert [b.id for b in await admin_blocks.list_for_day(db_session, [court.id], MONDAY)] == [
        late.id
    ]
    assert await admin_blocks.list_for_day(db_session, [court.id], TUESDAY) == []
    # ...while find_overlapping() compares instants, so it still sees the part after midnight.
    found = await admin_blocks.find_overlapping(
        db_session, [court.id], _ist(TUESDAY, 0), _ist(TUESDAY, 1)
    )
    assert [b.id for b in found] == [late.id]


async def test_an_early_ist_block_is_listed_on_its_ist_date_not_the_utc_one(
    db_session: AsyncSession,
) -> None:
    # 00:30 IST on Tuesday is 19:00 UTC on Monday.
    court = await make_venue(db_session)
    early = await make_block(db_session, court, _ist(TUESDAY, 0, 30), _ist(TUESDAY, 1, 30))

    assert early.block_date == TUESDAY
    assert [b.id for b in await admin_blocks.list_for_day(db_session, [court.id], TUESDAY)] == [
        early.id
    ]
    assert await admin_blocks.list_for_day(db_session, [court.id], MONDAY) == []


async def test_utc_and_ist_inputs_find_the_same_bookings_and_blocks(
    db_session: AsyncSession,
) -> None:
    court = await make_venue(db_session, capacity=4)
    for _ in range(3):
        await make_booking(db_session, await make_student(db_session), court, _ist(MONDAY, 17))
    await make_block(db_session, court, _ist(MONDAY, 18), _ist(MONDAY, 19))
    start_ist, end_ist = _ist(MONDAY, 17, 30), _ist(MONDAY, 18, 30)
    start_utc, end_utc = start_ist.astimezone(UTC), end_ist.astimezone(UTC)

    assert await count_confirmed_overlapping(db_session, court.id, start_utc, end_utc) == 3
    assert await count_confirmed_overlapping(db_session, court.id, start_ist, end_ist) == 3
    assert await taken_spot_numbers(db_session, court.id, start_utc, end_utc) == {1, 2, 3}
    ist_blocks = await admin_blocks.find_overlapping(db_session, [court.id], start_ist, end_ist)
    utc_blocks = await admin_blocks.find_overlapping(db_session, [court.id], start_utc, end_utc)
    assert [b.id for b in ist_blocks] == [b.id for b in utc_blocks]
    assert len(ist_blocks) == 1


async def test_bookings_touching_across_midnight_do_not_overlap(db_session: AsyncSession) -> None:
    court = await make_venue(db_session, capacity=1)
    student = await make_student(db_session)
    await make_booking(db_session, student, court, _ist(MONDAY, 23), end=_ist(TUESDAY, 0))

    assert (
        await count_confirmed_overlapping(db_session, court.id, _ist(TUESDAY, 0), _ist(TUESDAY, 1))
        == 0
    )
    assert (
        await count_confirmed_overlapping(
            db_session, court.id, _ist(MONDAY, 23, 59), _ist(TUESDAY, 0, 1)
        )
        == 1
    )


# --- Empty inputs and the overlap guard ----------------------------------------------------


async def test_find_overlapping_with_no_courts_finds_nothing(db_session: AsyncSession) -> None:
    court = await make_venue(db_session)
    await make_block(db_session, court, _ist(MONDAY, 16), _ist(MONDAY, 17))

    assert (
        await admin_blocks.find_overlapping(db_session, [], _ist(MONDAY, 0), _ist(TUESDAY, 0)) == []
    )
    assert await admin_blocks.list_for_day(db_session, [], MONDAY) == []


async def test_find_overlapping_can_exclude_every_block(db_session: AsyncSession) -> None:
    court = await make_venue(db_session)
    first = await make_block(db_session, court, _ist(MONDAY, 16), _ist(MONDAY, 17))
    second = await make_block(db_session, court, _ist(MONDAY, 17), _ist(MONDAY, 18))

    found = await admin_blocks.find_overlapping(
        db_session,
        [court.id],
        _ist(MONDAY, 0),
        _ist(TUESDAY, 0),
        exclude_ids=[first.id, second.id, uuid.uuid4()],
    )
    assert found == []


@pytest.mark.parametrize("length", [timedelta(0), timedelta(minutes=-1)])
async def test_an_empty_range_never_counts_a_booking_around_it(
    db_session: AsyncSession, length: timedelta
) -> None:
    court = await make_venue(db_session)
    await make_booking(db_session, await make_student(db_session), court, _ist(MONDAY, 17))
    await make_block(db_session, court, _ist(MONDAY, 17), _ist(MONDAY, 18))
    instant = _ist(MONDAY, 17, 30)

    with pytest.raises(ValueError, match="start must be before end"):
        await count_confirmed_overlapping(db_session, court.id, instant, instant + length)
    with pytest.raises(ValueError, match="start must be before end"):
        await admin_blocks.find_overlapping(db_session, [court.id], instant, instant + length)


async def test_a_slot_kept_from_longer_hours_is_still_counted(db_session: AsyncSession) -> None:
    # A 90-minute booking from before the slot length became 60 overlaps two new slots.
    court = await make_venue(db_session, capacity=2)
    await make_booking(
        db_session,
        await make_student(db_session),
        court,
        _ist(MONDAY, 17),
        end=_ist(MONDAY, 18, 30),
    )

    for start in (_ist(MONDAY, 17), _ist(MONDAY, 18)):
        assert await taken_spot_numbers(
            db_session, court.id, start, start + timedelta(hours=1)
        ) == {1}
    assert (
        await count_confirmed_overlapping(
            db_session, court.id, _ist(MONDAY, 18, 30), _ist(MONDAY, 19, 30)
        )
        == 0
    )


# --- Boundary values straight into the tables ----------------------------------------------


@pytest.mark.parametrize(
    ("capacity", "accepted"), [(-1, False), (0, False), (1, True), (32767, True)]
)
async def test_venue_capacity_boundaries(
    db_session: AsyncSession, capacity: int, accepted: bool
) -> None:
    court = await make_venue(db_session)
    statement = text("UPDATE venues SET capacity = :capacity WHERE id = :id")
    if accepted:
        await db_session.execute(statement, {"capacity": capacity, "id": court.id})
        return
    async with expect_violation(db_session, "ck_venues_capacity_min"):
        await db_session.execute(statement, {"capacity": capacity, "id": court.id})


async def test_capacity_beyond_smallint_is_an_out_of_range_error(db_session: AsyncSession) -> None:
    court = await make_venue(db_session)

    with pytest.raises(DBAPIError) as excinfo:
        await db_session.execute(
            text("UPDATE venues SET capacity = 32768 WHERE id = :id"), {"id": court.id}
        )
    await db_session.rollback()
    assert getattr(excinfo.value.orig, "sqlstate", None) == "22003"


@pytest.mark.parametrize(
    ("spot_no", "accepted"), [(-1, False), (0, False), (1, True), (32767, True)]
)
async def test_spot_number_boundaries(
    db_session: AsyncSession, spot_no: int, accepted: bool
) -> None:
    court = await make_venue(db_session, capacity=1)
    student = await make_student(db_session)
    if accepted:
        await make_booking(db_session, student, court, _ist(MONDAY, 17), spot_no=spot_no)
        return
    async with expect_violation(db_session, "ck_bookings_spot_no_min"):
        await make_booking(db_session, student, court, _ist(MONDAY, 17), spot_no=spot_no)


@pytest.mark.parametrize("reason", ["\t", "\n", "\N{NO-BREAK SPACE}", "\N{ZERO WIDTH SPACE}"])
async def test_the_blank_reason_backstop_strips_spaces_only(
    db_session: AsyncSession, reason: str
) -> None:
    """Documented: btrim() strips spaces only, so the API owns every other blank check."""
    court = await make_venue(db_session)

    block = await make_block(db_session, court, _ist(MONDAY, 16), _ist(MONDAY, 17), reason=reason)

    assert block.reason == reason


@pytest.mark.parametrize("reason", [" ", "     "])
async def test_a_reason_of_spaces_is_rejected(db_session: AsyncSession, reason: str) -> None:
    court = await make_venue(db_session)

    async with expect_violation(db_session, "ck_admin_blocks_reason_not_blank"):
        await make_block(db_session, court, _ist(MONDAY, 16), _ist(MONDAY, 17), reason=reason)


@pytest.mark.parametrize(
    "roles",
    ["{}", "{super_admin,NULL}", "{reception_admin}", "{super_admin,view_only}", "{Super_Admin}"],
)
async def test_approver_roles_that_are_never_accepted(db_session: AsyncSession, roles: str) -> None:
    await db_session.execute(
        text("INSERT INTO system_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
    )
    async with expect_violation(db_session, "ck_system_settings_id_approver_roles_valid"):
        await db_session.execute(
            text(f"UPDATE system_settings SET id_approver_roles = '{roles}'::text[]")  # noqa: S608
        )


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("block_date", None),
        ("venue_id", None),
        ("reason", None),
        ("created_by", None),
    ],
)
async def test_block_columns_are_not_null(
    db_session: AsyncSession, column: str, value: object
) -> None:
    court = await make_venue(db_session)
    block = await make_block(db_session, court, _ist(MONDAY, 16), _ist(MONDAY, 17))

    with pytest.raises(DBAPIError) as excinfo:
        await db_session.execute(
            text(f"UPDATE admin_blocks SET {column} = :value WHERE id = :id"),  # noqa: S608
            {"value": value, "id": block.id},
        )
    await db_session.rollback()
    assert getattr(excinfo.value.orig, "sqlstate", None) == "23502"


# --- id_photos and programs reads -----------------------------------------------------------


async def test_id_photo_paths_are_read_for_students_only(db_session: AsyncSession) -> None:
    student = await make_student(db_session)
    no_card = await make_student(db_session, status=VerificationStatus.PENDING, with_id_card=False)
    staff = await make_staff(db_session)

    assert await id_photos.get_front_path(db_session, student.id) == student.id_card_front_path
    assert await id_photos.get_back_path(db_session, student.id) == student.id_card_back_path
    for user_id in (no_card.id, staff.id, uuid.uuid4()):
        assert await id_photos.get_front_path(db_session, user_id) is None
        assert await id_photos.get_back_path(db_session, user_id) is None


async def test_a_promoted_students_photos_are_not_served(db_session: AsyncSession) -> None:
    student = await make_student(db_session)
    await db_session.execute(
        text(
            "UPDATE users SET role = 'reception_admin', verification_status = 'APPROVED', "
            "verified_until = NULL WHERE id = :id"
        ),
        {"id": student.id},
    )

    assert await id_photos.get_front_path(db_session, student.id) is None
    assert await id_photos.get_back_path(db_session, student.id) is None


async def test_list_active_programmes_by_name_and_get_any(db_session: AsyncSession) -> None:
    zeta = await make_program(db_session, name="Zeta Programme")
    alpha = await make_program(db_session, name="Alpha Programme")
    old = await make_program(db_session, name="Beta Programme", is_active=False)

    active = await programs.list_active(db_session)

    names = [program.name for program in active]
    assert names.index("Alpha Programme") < names.index("Zeta Programme")
    assert "Beta Programme" not in names
    assert (await programs.get(db_session, old.id)) is old
    assert (await programs.get(db_session, zeta.id)) is zeta
    assert alpha in active
    assert await programs.get(db_session, -1) is None
    assert await programs.get(db_session, 2**31 - 1) is None


# --- Audit batches ---------------------------------------------------------------------------


async def test_a_batch_with_one_secret_key_writes_nothing_once_rolled_back(
    db_session: AsyncSession,
) -> None:
    staff = await make_staff(db_session, role=Role.SUPER_ADMIN)
    await db_session.commit()

    with pytest.raises(ValueError, match="must not include"):
        await record_audit_batch(
            db_session,
            actor=staff,
            action=AuditAction.ID_BULK_APPROVED,
            target_type=AuditTarget.USER,
            entries=[
                AuditEntry(uuid.uuid4(), after={"verification_status": "APPROVED"}),
                AuditEntry(uuid.uuid4(), after={"session_token": "abc"}),
            ],
        )
    await db_session.rollback()

    assert await db_session.scalar(text("SELECT count(*) FROM audit_logs")) == 0


async def test_booking_status_values_outside_the_enum_never_load(db_session: AsyncSession) -> None:
    court = await make_venue(db_session)
    booking = await make_booking(db_session, await make_student(db_session), court, _ist(MONDAY, 9))

    async with expect_violation(db_session, "ck_bookings_status"):
        await db_session.execute(
            text("UPDATE bookings SET status = 'confirmed' WHERE id = :id"), {"id": booking.id}
        )
    assert BookingStatus.CONFIRMED.value == "CONFIRMED"
