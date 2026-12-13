"""``POST /bookings``: book exactly one spot in one slot (booking-engine.md section 2; #51).

``book_spot`` is the single booking-write function. The staff manual booking and undo no-show
reuse it (coding-standards.md "Backend layering"), so the lock order, the re-checks under the
locks and the ``spot_no`` rule live here and nowhere else. It owns the transaction: it takes the
row locks ``users`` (``FOR NO KEY UPDATE``) -> ``sports`` (``FOR SHARE``) -> ``venues``
(``FOR UPDATE``), runs the steps below in that order, inserts the booking and commits.

Every read after step 2 happens after all three locks are held. PostgreSQL's READ COMMITTED
isolation gives each statement a fresh snapshot, so those reads see every committed booking, and
the venue lock keeps another booking for this court from committing before ours does. Anything
raised before the commit leaves nothing behind: ``get_session`` rolls the transaction back.

Steps (the error each raises in brackets): 1 window shape [400 INVALID_WINDOW]; 2 locks [404
NOT_FOUND]; 3 verified student [403 ACCOUNT_UNVERIFIED]; 4 court active and not blocked [409
SLOT_UNAVAILABLE]; 5 time [400 INVALID_WINDOW]; 6 one spot per student [409
ALREADY_BOOKED_THIS_SLOT]; 7 quota [409 QUOTA_EXCEEDED]; 8 capacity [409 SLOT_FULL]; 9 spot
number; 10 insert and commit; 11 unique-index backstop [409 ALREADY_BOOKED_THIS_SLOT / SLOT_FULL].

No audit row and no email: a student's own booking is not a staff mutation (audit_logs) and has
no email trigger (business-rules.md Rule 7).
"""

import logging
from datetime import date, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import SESSION_ENDED_MESSAGE
from app.core.errors import ApiError, ErrorCode
from app.core.time import to_ist
from app.db.errors import map_integrity_error
from app.models.booking import Booking
from app.models.enums import BookingStatus
from app.models.sport import Sport, Venue
from app.models.system_settings import SystemSettings
from app.models.user import User
from app.repositories import admin_blocks as blocks_repo
from app.repositories import bookings as bookings_repo
from app.repositories import sports as sports_repo
from app.repositories import users as users_repo
from app.repositories.system_settings import get_system_settings
from app.schemas.booking import BookingOut
from app.services.quota import QuotaBlocker, quota_blocker
from app.services.slots import (
    BlockSpan,
    SettingsSnapshot,
    build_day_segments,
    find_bookable_segment,
    is_past,
)
from app.services.verification import assert_can_book

logger = logging.getLogger(__name__)

NOT_A_SLOT_MESSAGE = "That isn't a bookable time. Please pick a slot from the list."
OUTSIDE_WINDOW_MESSAGE = "You can only book from today up to {days} day(s) ahead."
SLOT_OVER_MESSAGE = "That slot is over, or too close to its end to book."
UNKNOWN_COURT_MESSAGE = "We couldn't find that court."
COURT_CLOSED_MESSAGE = "That court isn't available right now."
ALREADY_BOOKED_MESSAGE = "You already have a spot in this slot."
SLOT_FULL_MESSAGE = "Sorry, that spot just went."
QUOTA_MESSAGES: dict[QuotaBlocker, str] = {
    "daily": "You've used your bookings for today.",
    "per_court": "You've used your bookings on this court for today.",
    "max_courts": "You can't play on more courts today.",
}


def _blocked_message(reason: str | None) -> str:
    return f"That slot is closed: {reason}." if reason else "That slot is closed."


async def book_spot(
    session: AsyncSession,
    *,
    student: User,
    venue_id: int,
    start: datetime,
    end: datetime,
    now: datetime,
    enforce_window: bool = True,
    enforce_quota: bool = True,
) -> BookingOut:
    """Book one spot for ``student`` in ``[start, end)`` on ``venue_id`` and commit.

    ``start`` and ``end`` must be timezone-aware (any zone); ``now`` is the server's IST clock.
    ``enforce_window=False`` (staff manual booking, which may book beyond
    ``advance_booking_days``) skips the advance-window upper bound and the walk-in cutoff; the
    window must still start today or later and still match a generated slot exactly.
    ``enforce_quota=False`` skips step 7 (``bypass_quota``).

    Raises ``ApiError`` with the documented code for each failed step; see the module docstring.
    """
    now = to_ist(now)
    try:
        start_ist, end_ist = to_ist(start), to_ist(end)
    except OverflowError:
        # A valid ISO timestamp near year 1 or 9999 whose IST time leaves the datetime range.
        raise ApiError(400, ErrorCode.INVALID_WINDOW, NOT_A_SLOT_MESSAGE) from None
    # Step 1. booking_date is always derived here, never taken from the client.
    if start_ist >= end_ist:
        raise ApiError(400, ErrorCode.INVALID_WINDOW, NOT_A_SLOT_MESSAGE)
    booking_date = start_ist.date()

    # Step 2. Locks, always users -> sports -> venues. The unlocked venue read only finds the
    # sport to lock; everything is re-read under the locks.
    venue = await sports_repo.get_venue(session, venue_id)
    if venue is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, UNKNOWN_COURT_MESSAGE)
    user = await users_repo.get_for_update(session, student.id)
    if user is None:
        raise ApiError(401, ErrorCode.UNAUTHENTICATED, SESSION_ENDED_MESSAGE)
    sport = await sports_repo.lock_sport_shared(session, venue.sport_id)
    locked_venue = await sports_repo.lock_venue(session, venue_id)
    if sport is None or locked_venue is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, UNKNOWN_COURT_MESSAGE)
    venue = locked_venue
    if venue.sport_id != sport.id:
        # The court was moved to another sport between the read and the locks (not possible in
        # the V1 API; rejected rather than retried). Locking the right sport now would go back
        # up the lock order.
        raise ApiError(409, ErrorCode.SLOT_UNAVAILABLE, COURT_CLOSED_MESSAGE)
    settings = await get_system_settings(session)

    # Step 3. First check after the locks: a concurrent revoke or shortened verified_until is seen.
    assert_can_book(user, booking_date, now.date())

    # Step 4. Court and sport still active, no block overlapping the window.
    if not (sport.is_active and venue.is_active):
        raise ApiError(409, ErrorCode.SLOT_UNAVAILABLE, COURT_CLOSED_MESSAGE)
    blocks = await blocks_repo.find_overlapping(session, [venue.id], start_ist, end_ist)
    if blocks:
        reason = blocks[0].reason
        raise ApiError(
            409,
            ErrorCode.SLOT_UNAVAILABLE,
            _blocked_message(reason),
            details={"block_reason": reason},
        )

    # Step 5. Time: inside the booking window, an exact generated slot, enough time left.
    _check_time(settings, booking_date, now, enforce_window)
    snapshot = SettingsSnapshot.from_row(settings)
    day_blocks = await blocks_repo.list_for_day(session, [venue.id], booking_date)
    segments = build_day_segments(
        booking_date,
        snapshot,
        sport.slot_duration_override,
        [BlockSpan.from_model(b) for b in day_blocks],
    )
    segment = find_bookable_segment(segments, start_ist, end_ist)
    if segment is None:
        raise ApiError(400, ErrorCode.INVALID_WINDOW, NOT_A_SLOT_MESSAGE)
    if enforce_window and is_past(segment, now, snapshot):
        raise ApiError(400, ErrorCode.INVALID_WINDOW, SLOT_OVER_MESSAGE)

    # Step 6. One spot per student on this court (checked per court, as documented).
    if await bookings_repo.user_has_confirmed_overlapping(
        session, user.id, venue.id, start_ist, end_ist
    ):
        raise ApiError(409, ErrorCode.ALREADY_BOOKED_THIS_SLOT, ALREADY_BOOKED_MESSAGE)

    # Step 7. Quota, the same rules as GET /slots (app.services.quota).
    if enforce_quota:
        blocker = await quota_blocker(session, settings, user, venue, sport, booking_date)
        if blocker is not None:
            raise ApiError(409, ErrorCode.QUOTA_EXCEEDED, QUOTA_MESSAGES[blocker])

    # Steps 8 and 9. Capacity, then the lowest free spot number.
    taken = await bookings_repo.count_confirmed_overlapping(session, venue.id, start_ist, end_ist)
    if taken >= venue.capacity:
        raise ApiError(409, ErrorCode.SLOT_FULL, SLOT_FULL_MESSAGE)
    taken_spots = await bookings_repo.taken_spot_numbers(session, venue.id, start_ist, end_ist)
    spot_no = bookings_repo.lowest_free_spot(taken_spots, venue.capacity)
    if spot_no is None:
        raise ApiError(409, ErrorCode.SLOT_FULL, SLOT_FULL_MESSAGE)

    # Steps 10 and 11. Insert and commit; the unique indexes are the backstop if a code path ever
    # skips the locks. They must never surface as a 500.
    try:
        booking = await bookings_repo.add_booking(
            session,
            user_id=user.id,
            venue_id=venue.id,
            sport_id=sport.id,
            booking_date=booking_date,
            start=start_ist,
            end=end_ist,
            spot_no=spot_no,
            created_at=now,
        )
        await session.commit()
    except IntegrityError as exc:
        mapped = map_integrity_error(exc)
        if mapped is None:
            raise
        raise mapped from exc

    logger.info(
        "booking.created",
        extra={
            "booking_id": str(booking.id),
            "venue_id": venue.id,
            "user_id": str(user.id),
            "spot_no": spot_no,
        },
    )
    return _booking_out(booking, venue, sport, booked_count=taken + 1)


def _check_time(
    settings: SystemSettings, booking_date: date, now: datetime, enforce_window: bool
) -> None:
    """``booking_date`` in ``[today_ist, today_ist + advance_booking_days]`` (step 5, part 1)."""
    today = now.date()
    # Compare day counts: today + advance_booking_days can leave the date range (the column is
    # only checked >= 0), which would raise OverflowError on every booking.
    too_far = (booking_date - today).days > settings.advance_booking_days
    if booking_date < today or (enforce_window and too_far):
        raise ApiError(
            400,
            ErrorCode.INVALID_WINDOW,
            OUTSIDE_WINDOW_MESSAGE.format(days=settings.advance_booking_days),
        )


def _booking_out(booking: Booking, venue: Venue, sport: Sport, *, booked_count: int) -> BookingOut:
    """The response: the booking and its slot's counts, all times in IST."""
    return BookingOut(
        id=booking.id,
        user_id=booking.user_id,
        venue_id=venue.id,
        venue_name=venue.name,
        sport_id=sport.id,
        sport_name=sport.name,
        booking_date=booking.booking_date,
        start_time=to_ist(booking.start_time),
        end_time=to_ist(booking.end_time),
        status=booking.status,
        spot_no=booking.spot_no,
        cancellation_reason=booking.cancellation_reason,
        created_at=to_ist(booking.created_at),
        capacity=venue.capacity,
        booked_count=booked_count,
    )


async def cancel_student_bookings(
    session: AsyncSession, user: User, *, after: datetime, reason: str
) -> list[Booking]:
    """Cancel ``user``'s ``CONFIRMED`` bookings that end after ``after`` and return them.

    The shared cancellation for a student who loses access (#42): staff removal uses it now, and
    revocation (#42) and ID-photo deletion (#44) are meant to. Each returned booking becomes
    ``CANCELLED_BY_ADMIN`` with ``reason`` as its ``cancellation_reason`` (which restores the
    quota, Rule 2); one in progress is included. Rows are locked in id order after the caller's
    ``users`` lock, and only rows still ``CONFIRMED`` under the lock change, so a concurrent
    self-cancel is never overwritten. No venue lock: freeing spots can't exceed capacity
    (booking-engine.md §2). Does not commit, audit or email: the caller does, in its transaction
    (one email through ``notifications.enqueue_booking_cancelled``).
    """
    bookings = await bookings_repo.lock_confirmed_for_user_ending_after(session, user.id, after)
    for booking in bookings:
        booking.status = BookingStatus.CANCELLED_BY_ADMIN
        booking.cancellation_reason = reason
    await session.flush()
    return bookings
