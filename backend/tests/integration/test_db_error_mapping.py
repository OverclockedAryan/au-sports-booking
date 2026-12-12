"""map_integrity_error() on real PostgreSQL violations, built with the factories (#21)."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError, ErrorCode
from app.core.time import IST
from app.db.errors import (
    CALLER_HANDLED_CONSTRAINTS,
    CONSTRAINT_ERRORS,
    EXCLUSION_VIOLATION,
    UNIQUE_VIOLATION,
    constraint_name,
    map_integrity_error,
    sqlstate,
)
from app.models import Sport, Venue
from tests.factories import (
    make_block,
    make_booking,
    make_program,
    make_sport,
    make_staff,
    make_student,
    make_venue,
)

pytestmark = pytest.mark.db

SLOT = datetime(2026, 12, 14, 17, 0, tzinfo=IST)
DUPLICATE_MESSAGE = "That name is already used."


async def _violation(session: AsyncSession, write: Awaitable[object]) -> IntegrityError:
    """Run ``write`` (which flushes), expect an ``IntegrityError`` and roll back to the SAVEPOINT.

    Rows committed earlier in the test stay; objects are expired, so re-read them.
    """
    with pytest.raises(IntegrityError) as excinfo:
        await write
    await session.rollback()
    return excinfo.value


def _assert_api_error(mapped: ApiError | None, status: int, code: ErrorCode, message: str) -> None:
    assert mapped is not None
    assert (mapped.status_code, mapped.error_code, mapped.message) == (status, code, message)


async def test_second_spot_for_one_student_is_already_booked(db_session: AsyncSession) -> None:
    court = await make_venue(db_session, capacity=4)
    student = await make_student(db_session)
    await make_booking(db_session, student, court, SLOT)
    await db_session.commit()

    # A second CONFIRMED spot in the same slot, as code that skipped the lock might insert it.
    exc = await _violation(db_session, make_booking(db_session, student, court, SLOT, spot_no=2))

    assert constraint_name(exc) == "uq_bookings_venue_start_user"
    _assert_api_error(
        map_integrity_error(exc),
        409,
        ErrorCode.ALREADY_BOOKED_THIS_SLOT,
        "You already have a spot at this time.",
    )


async def test_two_students_on_one_spot_is_slot_full(db_session: AsyncSession) -> None:
    court = await make_venue(db_session, capacity=4)
    first, second = [await make_student(db_session) for _ in range(2)]
    await make_booking(db_session, first, court, SLOT)
    await db_session.commit()

    exc = await _violation(db_session, make_booking(db_session, second, court, SLOT, spot_no=1))

    assert constraint_name(exc) == "uq_bookings_venue_start_spot"
    _assert_api_error(
        map_integrity_error(exc), 409, ErrorCode.SLOT_FULL, "Sorry, that spot just went."
    )


async def test_overlapping_blocks_on_one_court_are_slot_unavailable(
    db_session: AsyncSession,
) -> None:
    court = await make_venue(db_session)
    admin = await make_staff(db_session)
    await make_block(db_session, court, SLOT, SLOT + timedelta(hours=1), created_by=admin)
    await db_session.commit()

    exc = await _violation(
        db_session,
        make_block(
            db_session,
            court,
            SLOT + timedelta(minutes=30),
            SLOT + timedelta(minutes=90),
            created_by=admin,
        ),
    )

    assert constraint_name(exc) == "ex_admin_blocks_no_overlap"
    assert sqlstate(exc) == EXCLUSION_VIOLATION
    _assert_api_error(
        map_integrity_error(exc),
        409,
        ErrorCode.SLOT_UNAVAILABLE,
        "This overlaps another block on the same court.",
    )


async def test_duplicate_names_are_duplicate_resource(db_session: AsyncSession) -> None:
    sport = await make_sport(db_session, name="Badminton")
    await make_venue(db_session, sport, name="Court 1")
    await make_program(db_session, name="BTech")
    sport_id = sport.id
    await db_session.commit()

    async def same_court_name() -> Venue:
        # Each rollback expires the sport, so read it again.
        fresh = await db_session.get_one(Sport, sport_id)
        return await make_venue(db_session, fresh, name="Court 1")

    duplicates: dict[str, Callable[[], Awaitable[object]]] = {
        "uq_sports_name": lambda: make_sport(db_session, name="Badminton"),
        "uq_programs_name": lambda: make_program(db_session, name="BTech"),
        "uq_venues_sport_id_name": same_court_name,
    }
    for name, write in duplicates.items():
        exc = await _violation(db_session, write())

        assert constraint_name(exc) == name
        assert sqlstate(exc) == UNIQUE_VIOLATION
        _assert_api_error(
            map_integrity_error(exc), 409, ErrorCode.DUPLICATE_RESOURCE, DUPLICATE_MESSAGE
        )


async def test_duplicate_email_is_left_to_the_caller(db_session: AsyncSession) -> None:
    """``uq_users_email`` is not a duplicate name, so the mapping returns ``None``.

    Sign-in inserts with ON CONFLICT (email) DO NOTHING and adding staff answers
    ``409 ALREADY_STAFF`` (#68); the callers decide.
    """
    student = await make_student(db_session)
    email = student.email
    await db_session.commit()

    exc = await _violation(db_session, make_student(db_session, email=email))

    assert constraint_name(exc) == "uq_users_email"
    assert sqlstate(exc) == UNIQUE_VIOLATION
    assert map_integrity_error(exc) is None


async def test_primary_key_clash_is_not_a_duplicate_name(db_session: AsyncSession) -> None:
    program = await make_program(db_session)
    program_id = program.id
    await db_session.commit()
    db_session.expunge(program)  # so the identity map does not object before the database does

    exc = await _violation(db_session, make_program(db_session, id=program_id))

    assert constraint_name(exc) == "pk_programs"
    assert sqlstate(exc) == UNIQUE_VIOLATION
    assert map_integrity_error(exc) is None


async def test_check_and_foreign_key_violations_are_not_mapped(db_session: AsyncSession) -> None:
    court = await make_venue(db_session)
    student = await make_student(db_session)
    await db_session.commit()

    check = await _violation(db_session, make_booking(db_session, student, court, SLOT, spot_no=0))
    foreign_key = await _violation(db_session, make_student(db_session, program_id=999_999))
    lowercase = await _violation(
        db_session,
        _insert_raw_user(db_session, "Mixed.Case@ahduni.edu.in"),
    )

    assert constraint_name(check) == "ck_bookings_spot_no_min"
    assert constraint_name(foreign_key) == "fk_users_program_id_programs"
    assert constraint_name(lowercase) == "ck_users_email_lowercase"
    for exc in (check, foreign_key, lowercase):
        assert map_integrity_error(exc) is None


async def _insert_raw_user(session: AsyncSession, email: str) -> None:
    """Skip the model's lowercasing validator to hit ``ck_users_email_lowercase``."""
    await session.execute(text("INSERT INTO users (email) VALUES (:email)"), {"email": email})


async def test_registry_names_exist_and_cover_every_exclusion_constraint(
    db_session: AsyncSession,
) -> None:
    """The registry matches the migrated schema: no stale names, no unmapped 23P01 source."""
    rows = (
        await db_session.execute(
            text(
                "SELECT conname::text AS name, contype::text AS kind FROM pg_constraint "
                "JOIN pg_namespace ON pg_namespace.oid = connamespace "
                "WHERE nspname = 'public' "
                "UNION ALL "
                "SELECT indexrelid::regclass::text, 'i' FROM pg_index "
                "JOIN pg_class ON pg_class.oid = indexrelid "
                "JOIN pg_namespace ON pg_namespace.oid = relnamespace "
                "WHERE nspname = 'public' AND indisunique"
            )
        )
    ).all()
    names = {row.name for row in rows}
    exclusion = {row.name for row in rows if row.kind == "x"}

    assert set(CONSTRAINT_ERRORS) <= names
    assert names >= CALLER_HANDLED_CONSTRAINTS
    assert exclusion == {"ex_admin_blocks_no_overlap"}
    assert exclusion <= set(CONSTRAINT_ERRORS)
