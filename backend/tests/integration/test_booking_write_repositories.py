"""Repository functions ``POST /bookings`` adds (#51), against PostgreSQL.

``user_has_confirmed_overlapping`` and ``add_booking`` (``app.repositories.bookings``), and the
court reads ``get_venue``, ``lock_sport_shared`` and ``lock_venue`` (``app.repositories.sports``).
That the locks really block other transactions is shown in ``tests/concurrency`` (#59).
"""

from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ErrorCode
from app.core.time import IST
from app.db.errors import map_integrity_error
from app.models import Booking, Sport, Venue
from app.models.enums import BookingStatus
from app.repositories import bookings as bookings_repo
from app.repositories import sports as sports_repo
from tests.factories import make_booking, make_sport, make_student, make_venue

pytestmark = pytest.mark.db

START = datetime(2026, 12, 14, 9, tzinfo=IST)
END = START + timedelta(hours=1)


# --- user_has_confirmed_overlapping ------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        (START, END, True),  # the same slot
        (START + timedelta(minutes=30), END + timedelta(minutes=30), True),  # overlaps
        (START - timedelta(minutes=15), START + timedelta(minutes=15), True),
        (END, END + timedelta(hours=1), False),  # touches the end
        (START - timedelta(hours=1), START, False),  # touches the start
    ],
)
async def test_overlap_is_half_open(
    db_session: AsyncSession, start: datetime, end: datetime, expected: bool
) -> None:
    venue = await make_venue(db_session)
    student = await make_student(db_session)
    await make_booking(db_session, student, venue, START)
    assert (
        await bookings_repo.user_has_confirmed_overlapping(
            db_session, student.id, venue.id, start, end
        )
        is expected
    )


@pytest.mark.parametrize(
    "status",
    [BookingStatus.CANCELLED_BY_USER, BookingStatus.CANCELLED_BY_ADMIN, BookingStatus.NO_SHOW],
)
async def test_only_confirmed_bookings_hold_the_slot(
    db_session: AsyncSession, status: BookingStatus
) -> None:
    venue = await make_venue(db_session)
    student = await make_student(db_session)
    await make_booking(db_session, student, venue, START, status=status)
    assert not await bookings_repo.user_has_confirmed_overlapping(
        db_session, student.id, venue.id, START, END
    )


async def test_other_students_and_other_courts_do_not_count(db_session: AsyncSession) -> None:
    sport = await make_sport(db_session)
    venue, other_court = await make_venue(db_session, sport), await make_venue(db_session, sport)
    student, other = await make_student(db_session), await make_student(db_session)
    await make_booking(db_session, other, venue, START)
    await make_booking(db_session, student, other_court, START)
    assert not await bookings_repo.user_has_confirmed_overlapping(
        db_session, student.id, venue.id, START, END
    )


# --- add_booking -------------------------------------------------------------------------------


async def test_add_booking_inserts_a_confirmed_row_and_only_flushes(
    db_session: AsyncSession,
) -> None:
    venue = await make_venue(db_session)
    student = await make_student(db_session)
    created = datetime(2026, 12, 14, 7, tzinfo=IST)
    await db_session.commit()

    booking = await bookings_repo.add_booking(
        db_session,
        user_id=student.id,
        venue_id=venue.id,
        sport_id=venue.sport_id,
        booking_date=date(2026, 12, 14),
        start=START,
        end=END,
        spot_no=3,
        created_at=created,
    )

    await db_session.refresh(booking)  # the row is in the transaction: flushed
    assert booking.status is BookingStatus.CONFIRMED
    assert (booking.spot_no, booking.created_at, booking.cancellation_reason) == (3, created, None)
    venue_id = venue.id
    await db_session.rollback()  # nothing was committed
    count = select(func.count()).select_from(Booking).where(Booking.venue_id == venue_id)
    assert (await db_session.execute(count)).scalar_one() == 0


@pytest.mark.parametrize(
    ("same_user", "spot_no", "code"),
    [(True, 2, ErrorCode.ALREADY_BOOKED_THIS_SLOT), (False, 1, ErrorCode.SLOT_FULL)],
)
async def test_add_booking_raises_the_named_unique_violations(
    db_session: AsyncSession, same_user: bool, spot_no: int, code: ErrorCode
) -> None:
    venue = await make_venue(db_session, capacity=4)
    holder = await make_student(db_session)
    await make_booking(db_session, holder, venue, START, spot_no=1)
    user = holder if same_user else await make_student(db_session)

    with pytest.raises(IntegrityError) as info:
        await bookings_repo.add_booking(
            db_session,
            user_id=user.id,
            venue_id=venue.id,
            sport_id=venue.sport_id,
            booking_date=date(2026, 12, 14),
            start=START,
            end=END,
            spot_no=spot_no,
            created_at=START,
        )
    mapped = map_integrity_error(info.value)
    assert mapped is not None and (mapped.status_code, mapped.error_code) == (409, code)
    await db_session.rollback()


# --- get_venue, lock_sport_shared, lock_venue --------------------------------------------------


async def test_unknown_ids_are_none(db_session: AsyncSession) -> None:
    assert await sports_repo.get_venue(db_session, 999_999) is None
    assert await sports_repo.lock_venue(db_session, 999_999) is None
    assert await sports_repo.lock_sport_shared(db_session, 999_999) is None


async def test_inactive_court_and_sport_are_still_returned(db_session: AsyncSession) -> None:
    """The booking must see them to answer 409 SLOT_UNAVAILABLE rather than 404."""
    sport = await make_sport(db_session, is_active=False)
    venue = await make_venue(db_session, sport, is_active=False)
    assert await sports_repo.get_venue(db_session, venue.id) is venue
    assert await sports_repo.lock_sport_shared(db_session, sport.id) is sport
    assert await sports_repo.lock_venue(db_session, venue.id) is venue


async def test_reads_replace_a_stale_copy_held_by_the_session(db_session: AsyncSession) -> None:
    sport = await make_sport(db_session)
    venue = await make_venue(db_session, sport, capacity=4)
    for statement in (
        update(Venue).where(Venue.id == venue.id).values(capacity=2, is_active=False),
        update(Sport).where(Sport.id == sport.id).values(is_active=False),
    ):
        await db_session.execute(statement.execution_options(synchronize_session=False))
    assert venue.capacity == 4 and sport.is_active  # the session's copies are stale

    locked_sport = await sports_repo.lock_sport_shared(db_session, sport.id)
    assert locked_sport is sport and not sport.is_active
    locked_venue = await sports_repo.lock_venue(db_session, venue.id)
    assert locked_venue is venue and (venue.capacity, venue.is_active) == (2, False)

    await db_session.execute(
        update(Venue)
        .where(Venue.id == venue.id)
        .values(capacity=3)
        .execution_options(synchronize_session=False)
    )
    assert await sports_repo.get_venue(db_session, venue.id) is venue
    assert venue.capacity == 3
