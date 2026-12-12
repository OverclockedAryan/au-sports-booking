"""bookings table: spot numbers, partial unique indexes, status CHECKs, no EXCLUDE (#15)."""

import asyncio
import re
from datetime import datetime, timedelta
from typing import Any

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import selectinload

from app.core.time import IST, now_utc, to_ist
from app.models import Booking, Sport, User, Venue
from app.models.enums import BookingStatus, Role, VerificationStatus
from tests.conftest import make_alembic_config
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db

SLOT_START = datetime(2026, 12, 14, 17, 0, tzinfo=IST)
NOT_CONFIRMED = [
    BookingStatus.CANCELLED_BY_USER,
    BookingStatus.CANCELLED_BY_ADMIN,
    BookingStatus.NO_SHOW,
]
BOOKING_INDEXES = [
    "uq_bookings_venue_start_user",
    "uq_bookings_venue_start_spot",
    "idx_bookings_user_date_sport",
    "idx_bookings_venue_date",
]


async def _setup(
    session: AsyncSession, *, students: int = 2, courts: int = 1, capacity: int = 4
) -> tuple[list[User], list[Venue]]:
    """Commit a sport with ``courts`` courts and ``students`` students (kept after a violation)."""
    sport = Sport(name="Badminton")
    session.add(sport)
    await session.flush()
    venues = [
        Venue(sport_id=sport.id, name=f"Court {n}", capacity=capacity) for n in range(1, courts + 1)
    ]
    users = [User(email=f"student{n}@ahduni.edu.in") for n in range(1, students + 1)]
    session.add_all([*venues, *users])
    await session.commit()
    return users, venues


def _booking(
    user: User,
    venue: Venue,
    *,
    spot_no: int = 1,
    start: datetime = SLOT_START,
    end: datetime | None = None,
    status: BookingStatus = BookingStatus.CONFIRMED,
    **fields: Any,
) -> Booking:
    """A valid booking for a one-hour slot; NO_SHOW and CANCELLED_BY_ADMIN get their columns."""
    if status is BookingStatus.NO_SHOW:
        fields.setdefault("no_show_at", now_utc())
    if status is BookingStatus.CANCELLED_BY_ADMIN:
        fields.setdefault("cancellation_reason", "Practice")
    return Booking(
        user_id=user.id,
        venue_id=venue.id,
        sport_id=venue.sport_id,
        booking_date=to_ist(start).date(),
        start_time=start,
        end_time=end if end is not None else start + timedelta(hours=1),
        spot_no=spot_no,
        status=status,
        **fields,
    )


# --- Partial unique indexes: one spot per student, one student per spot --------------------


async def test_same_student_twice_in_one_slot_is_rejected(db_session: AsyncSession) -> None:
    (student, _), (court,) = await _setup(db_session)
    db_session.add(_booking(student, court, spot_no=1))
    await db_session.commit()

    async with expect_violation(db_session, "uq_bookings_venue_start_user"):
        db_session.add(_booking(student, court, spot_no=2))


async def test_direct_sql_insert_cannot_give_a_student_a_second_spot(
    db_session: AsyncSession,
) -> None:
    """A write that skips the booking service is still stopped by the index."""
    (student, _), (court,) = await _setup(db_session)
    insert = text(
        "INSERT INTO bookings "
        "(user_id, venue_id, sport_id, booking_date, start_time, end_time, spot_no) "
        "VALUES (:user_id, :venue_id, :sport_id, :booking_date, :start, :end, :spot_no)"
    )
    params = {
        "user_id": student.id,
        "venue_id": court.id,
        "sport_id": court.sport_id,
        "booking_date": SLOT_START.date(),
        "start": SLOT_START,
        "end": SLOT_START + timedelta(hours=1),
    }
    await db_session.execute(insert, {**params, "spot_no": 1})
    await db_session.commit()

    async with expect_violation(db_session, "uq_bookings_venue_start_user"):
        await db_session.execute(insert, {**params, "spot_no": 2})


async def test_two_students_on_one_spot_is_rejected(db_session: AsyncSession) -> None:
    (first, second), (court,) = await _setup(db_session)
    db_session.add(_booking(first, court, spot_no=1))
    await db_session.commit()

    async with expect_violation(db_session, "uq_bookings_venue_start_spot"):
        db_session.add(_booking(second, court, spot_no=1))


@pytest.mark.parametrize("status", NOT_CONFIRMED)
async def test_spot_of_a_booking_that_is_not_confirmed_can_be_reused(
    db_session: AsyncSession, status: BookingStatus
) -> None:
    (first, second), (court,) = await _setup(db_session)
    db_session.add(_booking(first, court, spot_no=1, status=status))
    await db_session.flush()

    db_session.add(_booking(second, court, spot_no=1))
    await db_session.flush()


@pytest.mark.parametrize("status", NOT_CONFIRMED)
async def test_student_can_book_again_where_their_earlier_booking_is_not_confirmed(
    db_session: AsyncSession, status: BookingStatus
) -> None:
    (student, _), (court,) = await _setup(db_session)
    db_session.add(_booking(student, court, spot_no=1, status=status))
    await db_session.flush()

    db_session.add(_booking(student, court, spot_no=1))
    await db_session.flush()


async def test_four_spots_on_one_court_and_slot(db_session: AsyncSession) -> None:
    students, (court,) = await _setup(db_session, students=4)
    db_session.add_all(
        [_booking(student, court, spot_no=n) for n, student in enumerate(students, start=1)]
    )
    await db_session.flush()

    count = (
        await db_session.execute(text("SELECT count(*) FROM bookings WHERE status = 'CONFIRMED'"))
    ).scalar_one()
    assert count == 4


async def test_same_student_and_spot_at_the_same_time_on_two_courts(
    db_session: AsyncSession,
) -> None:
    (student, _), (court_1, court_2) = await _setup(db_session, courts=2)
    db_session.add_all([_booking(student, court_1), _booking(student, court_2)])
    await db_session.flush()


async def test_lowering_capacity_keeps_higher_spot_numbers(db_session: AsyncSession) -> None:
    """No cross-table check of spot_no against venues.capacity (database.md)."""
    students, (court,) = await _setup(db_session, students=4)
    db_session.add_all(
        [_booking(student, court, spot_no=n) for n, student in enumerate(students, start=1)]
    )
    await db_session.flush()

    await db_session.execute(
        text("UPDATE venues SET capacity = 2 WHERE id = :id"), {"id": court.id}
    )
    spots = (
        await db_session.execute(text("SELECT spot_no FROM bookings ORDER BY spot_no"))
    ).scalars()
    assert list(spots) == [1, 2, 3, 4]


async def test_undo_no_show_cannot_reclaim_a_spot_someone_else_took(
    db_session: AsyncSession,
) -> None:
    """The spot index also guards UPDATEs back to CONFIRMED (the undo no-show backstop)."""
    (first, second), (court,) = await _setup(db_session)
    no_show = _booking(first, court, spot_no=1, status=BookingStatus.NO_SHOW)
    db_session.add_all([no_show, _booking(second, court, spot_no=1)])
    await db_session.commit()

    async with expect_violation(db_session, "uq_bookings_venue_start_spot"):
        no_show.status = BookingStatus.CONFIRMED
        no_show.no_show_at = None


# --- CHECK constraints --------------------------------------------------------------------


@pytest.mark.parametrize("spot_no", [0, -1])
async def test_spot_number_below_one_is_rejected(db_session: AsyncSession, spot_no: int) -> None:
    (student, _), (court,) = await _setup(db_session)

    async with expect_violation(db_session, "ck_bookings_spot_no_min"):
        db_session.add(_booking(student, court, spot_no=spot_no))


async def test_no_show_without_no_show_at_is_rejected(db_session: AsyncSession) -> None:
    (student, _), (court,) = await _setup(db_session)

    async with expect_violation(db_session, "ck_bookings_no_show_at"):
        db_session.add(_booking(student, court, status=BookingStatus.NO_SHOW, no_show_at=None))


@pytest.mark.parametrize(
    "status",
    [
        BookingStatus.CONFIRMED,
        BookingStatus.CANCELLED_BY_USER,
        BookingStatus.CANCELLED_BY_ADMIN,
    ],
)
async def test_no_show_at_on_a_booking_that_is_not_a_no_show_is_rejected(
    db_session: AsyncSession, status: BookingStatus
) -> None:
    (student, _), (court,) = await _setup(db_session)

    async with expect_violation(db_session, "ck_bookings_no_show_at"):
        db_session.add(_booking(student, court, status=status, no_show_at=now_utc()))


async def test_marking_and_undoing_a_no_show(db_session: AsyncSession) -> None:
    (student, _), (court,) = await _setup(db_session)
    staff = User(
        email="ravi.kumar@ahduni.edu.in",
        role=Role.RECEPTION_ADMIN,
        verification_status=VerificationStatus.APPROVED,
    )
    booking = _booking(student, court)
    db_session.add_all([staff, booking])
    await db_session.flush()

    booking.status = BookingStatus.NO_SHOW
    booking.no_show_at = now_utc()
    booking.no_show_by = staff.id
    await db_session.flush()

    booking.status = BookingStatus.CONFIRMED
    booking.no_show_at = None
    booking.no_show_by = None
    await db_session.flush()


@pytest.mark.parametrize("length", [timedelta(0), timedelta(minutes=-15)])
async def test_end_not_after_start_is_rejected(db_session: AsyncSession, length: timedelta) -> None:
    (student, _), (court,) = await _setup(db_session)

    async with expect_violation(db_session, "ck_bookings_time_order"):
        db_session.add(_booking(student, court, end=SLOT_START + length))


async def test_admin_cancel_without_a_reason_is_rejected(db_session: AsyncSession) -> None:
    (student, _), (court,) = await _setup(db_session)

    async with expect_violation(db_session, "ck_bookings_admin_cancel_has_reason"):
        db_session.add(
            _booking(
                student,
                court,
                status=BookingStatus.CANCELLED_BY_ADMIN,
                cancellation_reason=None,
            )
        )


async def test_admin_cancel_keeps_its_reason(db_session: AsyncSession) -> None:
    (student, _), (court,) = await _setup(db_session)
    db_session.add(
        _booking(
            student,
            court,
            status=BookingStatus.CANCELLED_BY_ADMIN,
            cancellation_reason="VERIFICATION_EXPIRED",
        )
    )
    await db_session.flush()


async def test_user_cancel_needs_no_reason(db_session: AsyncSession) -> None:
    (student, _), (court,) = await _setup(db_session)
    db_session.add(_booking(student, court, status=BookingStatus.CANCELLED_BY_USER))
    await db_session.flush()


async def test_unknown_status_is_rejected(db_session: AsyncSession) -> None:
    (student, _), (court,) = await _setup(db_session)

    async with expect_violation(db_session, "ck_bookings_status"):
        await db_session.execute(
            text(
                "INSERT INTO bookings (user_id, venue_id, sport_id, booking_date, start_time, "
                "end_time, spot_no, status) "
                "VALUES (:user_id, :venue_id, :sport_id, :booking_date, :start, :end, 1, "
                "'CANCELLED')"
            ),
            {
                "user_id": student.id,
                "venue_id": court.id,
                "sport_id": court.sport_id,
                "booking_date": SLOT_START.date(),
                "start": SLOT_START,
                "end": SLOT_START + timedelta(hours=1),
            },
        )


async def test_status_check_values_match_the_enum(db_session: AsyncSession) -> None:
    definition = (
        await db_session.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'ck_bookings_status' AND conrelid = 'bookings'::regclass"
            )
        )
    ).scalar_one()

    assert set(re.findall(r"'([^']*)'", definition)) == {status.value for status in BookingStatus}


async def test_check_constraint_names(db_session: AsyncSession) -> None:
    names = (
        await db_session.execute(
            text(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = 'bookings'::regclass AND contype = 'c'"
            )
        )
    ).scalars()

    assert set(names) == {
        "ck_bookings_spot_no_min",
        "ck_bookings_status",
        "ck_bookings_no_show_at",
        "ck_bookings_time_order",
        "ck_bookings_admin_cancel_has_reason",
    }


# --- Foreign keys -------------------------------------------------------------------------


async def test_foreign_keys_and_delete_rules(db_session: AsyncSession) -> None:
    rows = (
        await db_session.execute(
            text(
                "SELECT conname, confrelid::regclass::text, confdeltype::text FROM pg_constraint "
                "WHERE conrelid = 'bookings'::regclass AND contype = 'f'"
            )
        )
    ).all()

    # confdeltype: 'r' = ON DELETE RESTRICT, 'a' = NO ACTION (the default)
    assert {row[0]: (row[1], row[2]) for row in rows} == {
        "fk_bookings_user_id_users": ("users", "r"),
        "fk_bookings_venue_id_venues": ("venues", "r"),
        "fk_bookings_sport_id_sports": ("sports", "a"),
        "fk_bookings_no_show_by_users": ("users", "a"),
    }


async def test_student_with_a_booking_cannot_be_deleted(db_session: AsyncSession) -> None:
    (student, _), (court,) = await _setup(db_session)
    student_id = student.id
    db_session.add(_booking(student, court))
    await db_session.commit()

    async with expect_violation(db_session, "fk_bookings_user_id_users"):
        await db_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": student_id})


async def test_court_with_a_booking_cannot_be_deleted(db_session: AsyncSession) -> None:
    (student, _), (court,) = await _setup(db_session)
    court_id = court.id
    db_session.add(_booking(student, court))
    await db_session.commit()

    async with expect_violation(db_session, "fk_bookings_venue_id_venues"):
        await db_session.execute(text("DELETE FROM venues WHERE id = :id"), {"id": court_id})


# --- Defaults and relationships -----------------------------------------------------------


async def test_raw_insert_defaults(db_session: AsyncSession) -> None:
    (student, _), (court,) = await _setup(db_session)
    await db_session.execute(
        text(
            "INSERT INTO bookings "
            "(user_id, venue_id, sport_id, booking_date, start_time, end_time, spot_no) "
            "VALUES (:user_id, :venue_id, :sport_id, :booking_date, :start, :end, 1)"
        ),
        {
            "user_id": student.id,
            "venue_id": court.id,
            "sport_id": court.sport_id,
            "booking_date": SLOT_START.date(),
            "start": SLOT_START,
            "end": SLOT_START + timedelta(hours=1),
        },
    )

    booking = (await db_session.execute(select(Booking))).scalar_one()
    assert booking.id is not None
    assert booking.status is BookingStatus.CONFIRMED
    assert booking.created_at.tzinfo is not None
    assert booking.start_time == SLOT_START
    assert booking.cancellation_reason is None
    assert booking.no_show_at is None
    assert booking.no_show_by is None


async def test_orm_booking_defaults_to_confirmed(db_session: AsyncSession) -> None:
    (student, _), (court,) = await _setup(db_session)
    booking = Booking(
        user_id=student.id,
        venue_id=court.id,
        sport_id=court.sport_id,
        booking_date=SLOT_START.date(),
        start_time=SLOT_START,
        end_time=SLOT_START + timedelta(hours=1),
        spot_no=1,
    )
    db_session.add(booking)
    await db_session.flush()

    assert booking.status is BookingStatus.CONFIRMED
    assert booking.created_at.tzinfo is not None


async def test_relationships(db_session: AsyncSession) -> None:
    (student, _), (court,) = await _setup(db_session)
    staff = User(
        email="ravi.kumar@ahduni.edu.in",
        role=Role.RECEPTION_ADMIN,
        verification_status=VerificationStatus.APPROVED,
    )
    db_session.add(staff)
    await db_session.flush()
    db_session.add_all(
        [
            _booking(student, court, status=BookingStatus.NO_SHOW, no_show_by=staff.id),
            _booking(
                student,
                court,
                start=SLOT_START + timedelta(hours=1),
                status=BookingStatus.CONFIRMED,
            ),
        ]
    )
    await db_session.commit()
    db_session.expunge_all()

    result = await db_session.execute(
        select(Booking)
        .options(
            selectinload(Booking.user),
            selectinload(Booking.venue),
            selectinload(Booking.sport),
            selectinload(Booking.no_show_staff),
        )
        .order_by(Booking.start_time)
    )
    no_show, confirmed = result.scalars().all()

    assert no_show.user.email == "student1@ahduni.edu.in"
    assert no_show.venue.name == "Court 1"
    assert no_show.sport.name == "Badminton"
    assert no_show.no_show_staff is not None
    assert no_show.no_show_staff.email == "ravi.kumar@ahduni.edu.in"
    assert confirmed.user.email == "student1@ahduni.edu.in"
    assert confirmed.no_show_staff is None


# --- Indexes, no EXCLUDE, migration -------------------------------------------------------


def _normalize_indexdef(indexdef: str) -> str:
    without_casts = re.sub(r"::(character varying|text)", "", indexdef)
    return " ".join(without_casts.replace("(", " ").replace(")", " ").split())


async def _indexdef(session: AsyncSession, index: str) -> str:
    indexdef: str = (
        await session.execute(
            text("SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' AND indexname = :n"),
            {"n": index},
        )
    ).scalar_one()
    return indexdef


@pytest.mark.parametrize(
    ("index", "columns"),
    [
        ("uq_bookings_venue_start_user", "venue_id, start_time, user_id"),
        ("uq_bookings_venue_start_spot", "venue_id, start_time, spot_no"),
    ],
)
async def test_partial_unique_indexes(db_session: AsyncSession, index: str, columns: str) -> None:
    # e.g. "CREATE UNIQUE INDEX uq_bookings_venue_start_user ON public.bookings USING btree
    #       (venue_id, start_time, user_id) WHERE ((status)::text = 'CONFIRMED'::text)"
    normalized = _normalize_indexdef(await _indexdef(db_session, index))

    assert normalized.startswith(f"CREATE UNIQUE INDEX {index} ON ")
    assert re.search(r" ON (public\.)?bookings USING ", normalized)
    assert normalized.endswith(f"USING btree {columns} WHERE status = 'CONFIRMED'")


async def test_quota_index(db_session: AsyncSession) -> None:
    indexdef = await _indexdef(db_session, "idx_bookings_user_date_sport")
    normalized = _normalize_indexdef(indexdef)

    assert normalized.startswith("CREATE INDEX idx_bookings_user_date_sport ON ")
    assert "USING btree user_id, booking_date, sport_id WHERE " in normalized
    predicate = indexdef.split(" WHERE ", 1)[1]
    assert "status" in predicate
    assert set(re.findall(r"'([^']*)'", predicate)) == {"CONFIRMED", "NO_SHOW"}


async def test_today_board_index(db_session: AsyncSession) -> None:
    normalized = _normalize_indexdef(await _indexdef(db_session, "idx_bookings_venue_date"))

    assert normalized.startswith("CREATE INDEX idx_bookings_venue_date ON ")
    assert normalized.endswith("USING btree venue_id, booking_date, status")


async def test_bookings_has_no_exclusion_constraint(db_session: AsyncSession) -> None:
    count = (
        await db_session.execute(
            text(
                "SELECT count(*) FROM pg_constraint "
                "WHERE conrelid = 'bookings'::regclass AND contype = 'x'"
            )
        )
    ).scalar_one()

    assert count == 0


async def test_downgrading_the_bookings_revision_drops_table_and_indexes(
    migrated_engine: AsyncEngine,
) -> None:
    cfg = make_alembic_config(migrated_engine.url.render_as_string(hide_password=False))
    revision = ScriptDirectory.from_config(cfg).get_revision("0005")
    assert revision is not None
    assert isinstance(revision.down_revision, str)

    try:
        await asyncio.to_thread(command.downgrade, cfg, revision.down_revision)
        async with migrated_engine.connect() as conn:
            leftovers = (
                await conn.execute(
                    text(
                        "SELECT relname FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND relname::text = ANY(CAST(:names AS text[]))"
                    ),
                    {"names": ["bookings", *BOOKING_INDEXES]},
                )
            ).scalars()
            remaining = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND relname IN ('users', 'venues', 'sports')"
                    )
                )
            ).scalar_one()
            leftover_names = list(leftovers)
        assert leftover_names == []
        assert remaining == 3
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")
