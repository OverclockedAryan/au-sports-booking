"""``DELETE /api/v1/admin/staff/{id}`` cancels the bookings a removed staff member kept.

A student promoted to staff keeps their bookings (api-design.md). Removing staff access makes them
a ``PENDING`` student again, which is a loss of verification, so (decision of 13 Dec 2026) their
``CONFIRMED`` bookings that have not ended are cancelled exactly as a revocation cancels them:
``CANCELLED_BY_ADMIN`` with a human-readable reason, quota restored, and one
``BOOKING_CANCELLED_BY_ADMIN`` email listing them, all in the removal's transaction.
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, Booking, EmailOutbox, User
from app.models.enums import AuditAction, BookingStatus, EmailTemplate
from app.services.staff import STAFF_REMOVED_BOOKING_REASON
from tests.conftest import ClientAs, FreezeTime
from tests.factories import (
    make_booking,
    make_settings,
    make_sport,
    make_staff,
    make_student,
    make_venue,
)

pytestmark = pytest.mark.db

STAFF_PATH = "/api/v1/admin/staff"
NOW = "2026-12-11T09:00:00+05:30"  # 3:30 AM UTC


def _utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


async def _promote(client_as: ClientAs, actor: User, student: User) -> None:
    resp = await client_as(actor).post(STAFF_PATH, json={"email": student.email})
    assert resp.status_code == 201, resp.text


async def _remove(client_as: ClientAs, actor: User, member: User) -> None:
    resp = await client_as(actor).delete(f"{STAFF_PATH}/{member.id}")
    assert resp.status_code == 204, resp.text


async def _status(db: AsyncSession, booking: Booking) -> tuple[BookingStatus, str | None]:
    stmt = select(Booking.status, Booking.cancellation_reason).where(Booking.id == booking.id)
    row = (await db.execute(stmt)).one()
    return row.status, row.cancellation_reason


async def _emails(db: AsyncSession, user: User) -> list[EmailOutbox]:
    stmt = select(EmailOutbox).where(EmailOutbox.to_email == user.email)
    return list((await db.scalars(stmt)).all())


async def _removal_audit(db: AsyncSession, user: User) -> AuditLog:
    stmt = select(AuditLog).where(
        AuditLog.action_type == AuditAction.STAFF_REMOVED, AuditLog.target_id == str(user.id)
    )
    return (await db.scalars(stmt)).one()


async def test_only_bookings_that_have_not_ended_are_cancelled(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    frozen_time(NOW)
    actor = await make_staff(db_session)
    member = await make_student(db_session)
    court = await make_venue(db_session)
    past = await make_booking(db_session, member, court, _utc(10, 12))
    in_progress = await make_booking(db_session, member, court, _utc(11, 3))  # 8:30-9:30 AM
    later_today = await make_booking(db_session, member, court, _utc(11, 12))
    tomorrow = await make_booking(db_session, member, court, _utc(12, 4))
    self_cancelled = await make_booking(
        db_session, member, court, _utc(11, 10), status=BookingStatus.CANCELLED_BY_USER
    )
    no_show = await make_booking(
        db_session, member, court, _utc(11, 2), status=BookingStatus.NO_SHOW, no_show_at=_utc(11, 2)
    )
    await _promote(client_as, actor, member)

    await _remove(client_as, actor, member)

    cancelled = (BookingStatus.CANCELLED_BY_ADMIN, STAFF_REMOVED_BOOKING_REASON)
    assert await _status(db_session, in_progress) == cancelled
    assert await _status(db_session, later_today) == cancelled
    assert await _status(db_session, tomorrow) == cancelled
    assert await _status(db_session, past) == (BookingStatus.CONFIRMED, None)
    assert (await _status(db_session, self_cancelled))[0] == BookingStatus.CANCELLED_BY_USER
    assert (await _status(db_session, no_show))[0] == BookingStatus.NO_SHOW


async def test_other_players_in_the_same_slot_keep_their_spots(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    frozen_time(NOW)
    actor = await make_staff(db_session)
    member = await make_student(db_session)
    friend = await make_student(db_session)
    court = await make_venue(db_session)
    mine = await make_booking(db_session, member, court, _utc(11, 12))
    theirs = await make_booking(db_session, friend, court, _utc(11, 12))
    await _promote(client_as, actor, member)

    await _remove(client_as, actor, member)

    assert (await _status(db_session, mine))[0] == BookingStatus.CANCELLED_BY_ADMIN
    assert await _status(db_session, theirs) == (BookingStatus.CONFIRMED, None)
    assert await _emails(db_session, friend) == []


async def test_one_email_lists_every_cancelled_booking_with_the_same_reason(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    frozen_time(NOW)
    actor = await make_staff(db_session)
    member = await make_student(db_session, full_name="Riya Shah")
    badminton = await make_venue(
        db_session, sport=await make_sport(db_session, name="Badminton"), name="Court 1"
    )
    tennis = await make_venue(
        db_session, sport=await make_sport(db_session, name="Tennis"), name="Tennis Court"
    )
    tomorrow = await make_booking(db_session, member, tennis, _utc(12, 4))
    today = await make_booking(db_session, member, badminton, _utc(11, 12))
    await _promote(client_as, actor, member)

    await _remove(client_as, actor, member)

    [email] = await _emails(db_session, member)
    assert email.template == EmailTemplate.BOOKING_CANCELLED_BY_ADMIN
    assert email.payload == {
        "student_name": "Riya Shah",
        "cause": "STAFF_REMOVED",
        "reason": STAFF_REMOVED_BOOKING_REASON,
        "bookings": [  # sorted by start time
            {
                "booking_id": str(today.id),
                "sport_name": "Badminton",
                "venue_name": "Court 1",
                "start_time": "2026-12-11T17:30:00+05:30",
                "end_time": "2026-12-11T18:30:00+05:30",
            },
            {
                "booking_id": str(tomorrow.id),
                "sport_name": "Tennis",
                "venue_name": "Tennis Court",
                "start_time": "2026-12-12T09:30:00+05:30",
                "end_time": "2026-12-12T10:30:00+05:30",
            },
        ],
    }
    audit = await _removal_audit(db_session, member)
    assert sorted(audit.details["cancelled_booking_ids"]) == sorted(
        [str(today.id), str(tomorrow.id)]
    )


async def test_no_bookings_means_no_email_and_no_ids_in_the_audit(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    frozen_time(NOW)
    actor = await make_staff(db_session)
    member = await make_student(db_session)
    await make_booking(db_session, member, await make_venue(db_session), _utc(10, 12))  # ended
    await _promote(client_as, actor, member)

    await _remove(client_as, actor, member)

    assert await _emails(db_session, member) == []
    assert "cancelled_booking_ids" not in (await _removal_audit(db_session, member)).details


async def test_a_staff_member_who_was_never_a_student_is_removed_as_before(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    frozen_time(NOW)
    actor = await make_staff(db_session)
    member = await make_staff(db_session)

    await _remove(client_as, actor, member)

    assert await _emails(db_session, member) == []
