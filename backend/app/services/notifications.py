"""The "the sports office cancelled your booking" email (#57, #77): one payload for every cause.

``enqueue_booking_cancelled`` is the only place that builds the ``BOOKING_CANCELLED_BY_ADMIN``
payload, so every caller (staff cancel #57, blocks #58/#64, closing a court #66, revocation and a
shorter ID check #42, ID-photo deletion #44, staff removal) sends the shape #77 renders.
"""

from collections.abc import Sequence
from enum import StrEnum

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking import Booking
from app.models.email_outbox import EmailOutbox
from app.models.enums import EmailTemplate
from app.models.user import User
from app.repositories.email_outbox import enqueue_email

__all__ = ["CancellationCause", "enqueue_booking_cancelled"]


class CancellationCause(StrEnum):
    """``cause`` in the payload: #77 words the email from it (e.g. whether the quota line shows)."""

    STAFF_CANCEL = "STAFF_CANCEL"
    BLOCK = "BLOCK"
    VERIFICATION_SHORTENED = "VERIFICATION_SHORTENED"
    COURT_CLOSED = "COURT_CLOSED"
    ID_PHOTOS_DELETED = "ID_PHOTOS_DELETED"
    ACCESS_REVOKED = "ACCESS_REVOKED"
    # A student promoted to staff keeps their bookings; removing them cancels the rest.
    STAFF_REMOVED = "STAFF_REMOVED"


async def enqueue_booking_cancelled(
    session: AsyncSession,
    student: User,
    bookings: Sequence[Booking],
    reason: str,
    cause: CancellationCause,
) -> EmailOutbox | None:
    """Queue one email to ``student`` listing ``bookings`` by start time; nothing when empty.

    ``reason`` must be the bookings' stored ``cancellation_reason`` (database.md: the email says
    what My bookings says). Each booking's ``venue`` and ``sport`` must already be loaded. Adds
    the row to the caller's transaction, so it commits or rolls back with the cancellation.
    """
    if not bookings:
        return None
    ordered = sorted(bookings, key=lambda b: (b.start_time, b.id))
    return await enqueue_email(
        session,
        to_email=student.email,
        template=EmailTemplate.BOOKING_CANCELLED_BY_ADMIN,
        payload={
            "student_name": student.full_name or student.email,
            "cause": cause,
            "reason": reason,
            "bookings": [
                {
                    "booking_id": b.id,
                    "sport_name": b.sport.name,
                    "venue_name": b.venue.name,
                    "start_time": b.start_time,
                    "end_time": b.end_time,
                }
                for b in ordered
            ],
        },
    )
