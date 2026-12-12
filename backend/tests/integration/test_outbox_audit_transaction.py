"""A change, its email and its audit row commit or roll back together (#18, ADR-005).

One transaction holds two staff changes, each with its email and audit row: an ID approval (a
users row) and a staff cancellation of another student's booking (``CONFIRMED`` ->
``CANCELLED_BY_ADMIN``, with the ``cancellation_reason`` that ck_bookings_admin_cancel_has_reason
requires).
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST, now_utc
from app.models import Booking, Sport, User, Venue
from app.models.enums import (
    AuditAction,
    AuditTarget,
    BookingStatus,
    EmailTemplate,
    Role,
    VerificationStatus,
)
from app.repositories.audit_logs import add_audit_log
from app.repositories.email_outbox import enqueue_email

pytestmark = pytest.mark.db

EXPIRY = date(2027, 6, 30)
SLOT_START = datetime(2026, 12, 14, 17, 0, tzinfo=IST)
CANCEL_REASON = "Court 1 floor repair"


@dataclass(frozen=True)
class _Rows:
    staff: User
    student: User  # PENDING; approved in the transaction
    booked_student: User  # approved, holds the booking
    booking: Booking  # CONFIRMED; cancelled by staff in the transaction


async def _setup(session: AsyncSession) -> _Rows:
    """Commit a Reception admin, a waiting student, and an approved student's confirmed spot."""
    staff = User(
        email="ravi.kumar@ahduni.edu.in",
        full_name="Ravi Kumar",
        role=Role.RECEPTION_ADMIN,
        verification_status=VerificationStatus.APPROVED,
    )
    student = User(email="aarav@ahduni.edu.in", full_name="Aarav Patel")
    booked_student = User(
        email="diya@ahduni.edu.in",
        full_name="Diya Shah",
        verification_status=VerificationStatus.APPROVED,
        verified_until=EXPIRY,
    )
    sport = Sport(name="Badminton")
    session.add_all([staff, student, booked_student, sport])
    await session.flush()
    court = Venue(sport_id=sport.id, name="Court 1", capacity=4)
    session.add(court)
    await session.flush()
    booking = Booking(
        user_id=booked_student.id,
        venue_id=court.id,
        sport_id=sport.id,
        booking_date=SLOT_START.date(),
        start_time=SLOT_START,
        end_time=SLOT_START + timedelta(hours=1),
        spot_no=1,
        status=BookingStatus.CONFIRMED,
    )
    session.add(booking)
    await session.commit()
    return _Rows(staff=staff, student=student, booked_student=booked_student, booking=booking)


async def _approve_with_email_and_audit(session: AsyncSession, staff: User, student: User) -> None:
    """What an ID approval does in one transaction: update, queue the email, write the audit."""
    student.verification_status = VerificationStatus.APPROVED
    student.verified_until = EXPIRY
    student.approved_by = staff.id
    student.approved_at = now_utc()
    await enqueue_email(
        session,
        to_email=student.email,
        template=EmailTemplate.VERIFICATION_APPROVED,
        payload={"first_name": "Aarav", "verified_until": EXPIRY},
    )
    await add_audit_log(
        session,
        actor_id=staff.id,
        action=AuditAction.ID_APPROVED,
        target_type=AuditTarget.USER,
        target_id=student.id,
        before={"verification_status": VerificationStatus.PENDING},
        after={"verification_status": VerificationStatus.APPROVED, "verified_until": EXPIRY},
    )


async def _cancel_with_email_and_audit(
    session: AsyncSession, staff: User, booked_student: User, booking: Booking
) -> None:
    """What a staff cancellation does in one transaction: update, queue the email, write the audit.

    The first flush (inside ``enqueue_email``) writes the status change, so the bookings CHECKs
    run inside the transaction too.
    """
    booking.status = BookingStatus.CANCELLED_BY_ADMIN
    booking.cancellation_reason = CANCEL_REASON
    await enqueue_email(
        session,
        to_email=booked_student.email,
        template=EmailTemplate.BOOKING_CANCELLED_BY_ADMIN,
        payload={
            "first_name": "Diya",
            "court": "Badminton Court 1",
            "start": SLOT_START,
            "reason": CANCEL_REASON,
        },
    )
    await add_audit_log(
        session,
        actor_id=staff.id,
        action=AuditAction.BOOKING_CANCELLED_BY_STAFF,
        target_type=AuditTarget.BOOKING,
        target_id=booking.id,
        before={"status": BookingStatus.CONFIRMED},
        after={"status": BookingStatus.CANCELLED_BY_ADMIN, "cancellation_reason": CANCEL_REASON},
    )


async def _both_changes(session: AsyncSession, rows: _Rows) -> None:
    await _approve_with_email_and_audit(session, rows.staff, rows.student)
    await _cancel_with_email_and_audit(session, rows.staff, rows.booked_student, rows.booking)


async def _state(
    session: AsyncSession, student_id: uuid.UUID, booking_id: uuid.UUID
) -> dict[str, object]:
    """The student's status, the booking's status and reason, and the outbox and audit row counts.

    Read with raw SQL, so nothing comes from the session's identity map.
    """
    verification_status = (
        await session.execute(
            text("SELECT verification_status FROM users WHERE id = :id"), {"id": student_id}
        )
    ).scalar_one()
    booking = (
        await session.execute(
            text("SELECT status, cancellation_reason FROM bookings WHERE id = :id"),
            {"id": booking_id},
        )
    ).one()
    emails = (await session.execute(text("SELECT count(*) FROM email_outbox"))).scalar_one()
    audits = (await session.execute(text("SELECT count(*) FROM audit_logs"))).scalar_one()
    return {
        "verification_status": verification_status,
        "booking_status": booking.status,
        "cancellation_reason": booking.cancellation_reason,
        "emails": emails,
        "audits": audits,
    }


async def test_rollback_discards_the_changes_their_emails_and_their_audit_rows(
    db_session: AsyncSession,
) -> None:
    rows = await _setup(db_session)
    # Captured now: the rollback expires the ORM objects.
    student_id, booking_id = rows.student.id, rows.booking.id

    await _both_changes(db_session, rows)
    # The repositories flushed, so everything is in the database inside the transaction.
    assert await _state(db_session, student_id, booking_id) == {
        "verification_status": "APPROVED",
        "booking_status": "CANCELLED_BY_ADMIN",
        "cancellation_reason": CANCEL_REASON,
        "emails": 2,
        "audits": 2,
    }

    await db_session.rollback()

    assert await _state(db_session, student_id, booking_id) == {
        "verification_status": "PENDING",
        "booking_status": "CONFIRMED",
        "cancellation_reason": None,
        "emails": 0,
        "audits": 0,
    }


async def test_commit_keeps_the_changes_their_emails_and_their_audit_rows(
    db_session: AsyncSession,
) -> None:
    rows = await _setup(db_session)
    student_id, booking_id = rows.student.id, rows.booking.id

    await _both_changes(db_session, rows)
    await db_session.commit()
    # Nothing is left to roll back once the transaction has committed.
    await db_session.rollback()

    assert await _state(db_session, student_id, booking_id) == {
        "verification_status": "APPROVED",
        "booking_status": "CANCELLED_BY_ADMIN",
        "cancellation_reason": CANCEL_REASON,
        "emails": 2,
        "audits": 2,
    }
    emails = (
        await db_session.execute(
            text("SELECT to_email, template, payload FROM email_outbox ORDER BY template")
        )
    ).all()
    assert [tuple(email) for email in emails] == [
        (
            "diya@ahduni.edu.in",
            "BOOKING_CANCELLED_BY_ADMIN",
            {
                "first_name": "Diya",
                "court": "Badminton Court 1",
                "start": "2026-12-14T17:00:00+05:30",
                "reason": CANCEL_REASON,
            },
        ),
        (
            "aarav@ahduni.edu.in",
            "VERIFICATION_APPROVED",
            {"first_name": "Aarav", "verified_until": "2027-06-30"},
        ),
    ]
    audits = (
        await db_session.execute(
            text(
                "SELECT action_type, target_type, target_id, details FROM audit_logs "
                "ORDER BY action_type"
            )
        )
    ).all()
    assert [tuple(audit) for audit in audits] == [
        (
            "BOOKING_CANCELLED_BY_STAFF",
            "booking",
            str(booking_id),
            {
                "before": {"status": "CONFIRMED"},
                "after": {"status": "CANCELLED_BY_ADMIN", "cancellation_reason": CANCEL_REASON},
            },
        ),
        (
            "ID_APPROVED",
            "user",
            str(student_id),
            {
                "before": {"verification_status": "PENDING"},
                "after": {"verification_status": "APPROVED", "verified_until": "2027-06-30"},
            },
        ),
    ]
