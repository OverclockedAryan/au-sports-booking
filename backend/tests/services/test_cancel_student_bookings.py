"""``cancel_student_bookings``: the shared "this student lost access" cancellation (#42).

Used by staff removal now and by revocation (#42) and ID-photo deletion (#44) later: it cancels
only the student's ``CONFIRMED`` bookings that end after ``after``, in id order, and nothing else.
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Booking
from app.models.enums import BookingStatus
from app.services.bookings import cancel_student_bookings
from tests.factories import make_booking, make_settings, make_student, make_venue

pytestmark = pytest.mark.db

AFTER = datetime(2026, 12, 11, 3, 30, tzinfo=UTC)  # 9:00 AM IST


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


async def test_cancels_only_this_students_confirmed_bookings_that_have_not_ended(
    db_session: AsyncSession,
) -> None:
    student = await make_student(db_session)
    other = await make_student(db_session)
    court = await make_venue(db_session)
    ended = await make_booking(db_session, student, court, datetime(2026, 12, 11, 1, tzinfo=UTC))
    ends_now = await make_booking(
        db_session, student, court, datetime(2026, 12, 11, 2, 30, tzinfo=UTC), end=AFTER
    )
    running = await make_booking(db_session, student, court, datetime(2026, 12, 11, 3, tzinfo=UTC))
    later = await make_booking(db_session, student, court, datetime(2026, 12, 12, 3, tzinfo=UTC))
    others = await make_booking(db_session, other, court, datetime(2026, 12, 12, 3, tzinfo=UTC))

    cancelled = await cancel_student_bookings(
        db_session, student, after=AFTER, reason="Your access was stopped."
    )

    assert [b.id for b in cancelled] == sorted([running.id, later.id])
    assert all(b.venue.name == court.name and b.sport.id == court.sport_id for b in cancelled)
    rows = dict((await db_session.execute(select(Booking.id, Booking.status))).tuples().all())
    assert rows[running.id] == rows[later.id] == BookingStatus.CANCELLED_BY_ADMIN
    assert rows[ended.id] == rows[ends_now.id] == rows[others.id] == BookingStatus.CONFIRMED
    assert {b.cancellation_reason for b in cancelled} == {"Your access was stopped."}


async def test_nothing_to_cancel_returns_an_empty_list(db_session: AsyncSession) -> None:
    student = await make_student(db_session)

    assert await cancel_student_bookings(db_session, student, after=AFTER, reason="Gone.") == []
