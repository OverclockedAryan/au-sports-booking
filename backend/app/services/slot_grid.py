"""``GET /sports`` and ``GET /slots``: the student availability grid (booking-engine.md section 1).

Read-only: no locks, no commit. A fixed number of queries per request however many courts and
slots there are: settings (dependency), the sport, its active courts, the courts' blocks for the
day, the courts' ``CONFIRMED`` bookings for the day and the caller's quota bookings for the day.
Slot generation is #49 (``app.services.slots``); quota is ``app.services.quota``.

Privacy: bookings are reduced to counts and the caller's own booking id; no other user's
identifier is ever copied into the response.
"""

import uuid
from collections.abc import Sequence
from datetime import date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError, ErrorCode
from app.core.time import to_ist
from app.models.sport import Sport, Venue
from app.models.system_settings import SystemSettings
from app.models.user import User
from app.repositories import admin_blocks as blocks_repo
from app.repositories import bookings as bookings_repo
from app.repositories import sports as sports_repo
from app.repositories.bookings import DayBooking
from app.schemas.booking import (
    SlotGridOut,
    SlotOut,
    SlotState,
    SportOut,
    VenueOut,
    VenueSlotsOut,
)
from app.services.quota import QuotaBlocker, blocker_for_usage, load_day_usage
from app.services.slots import (
    BlockSpan,
    Segment,
    SettingsSnapshot,
    build_day_segments,
    is_past,
)

WINDOW_MESSAGE = "You can only view slots from today up to {days} day(s) ahead."


def slot_state(
    *,
    blocked: bool,
    is_mine: bool,
    past: bool,
    spots_left: int,
    capacity: int,
    quota_blocker: QuotaBlocker | None,
) -> SlotState:
    """The first rule that applies, in booking-engine.md section 1 order.

    ``blocked`` > ``mine`` > ``past`` > ``full`` > ``limit`` > ``last`` > ``open``. ``last`` needs
    ``capacity > 1`` so a whole court is only ever ``open`` or ``full``.
    """
    if blocked:
        return "blocked"
    if is_mine:
        return "mine"
    if past:
        return "past"
    if spots_left == 0:
        return "full"
    if quota_blocker is not None:
        return "limit"
    if capacity > 1 and spots_left == 1:
        return "last"
    return "open"


def _overlaps(booking: DayBooking, segment: Segment) -> bool:
    """Half-open overlap: a booking ending when the slot starts does not take a spot in it."""
    return booking.start_time < segment.end and booking.end_time > segment.start


def build_venue_slots(
    venue: Venue,
    segments: Sequence[Segment],
    bookings: Sequence[DayBooking],
    *,
    caller_id: uuid.UUID,
    now: datetime,
    settings: SettingsSnapshot,
    quota_blocker: QuotaBlocker | None,
) -> VenueSlotsOut:
    """Slots of one court with counts and the caller's own state.

    ``bookings`` are the court's ``CONFIRMED`` bookings for the day. ``quota_blocker`` is the
    caller's blocker for this court (the same for every slot of it).
    """
    slots: list[SlotOut] = []
    for segment in segments:
        taken = [b for b in bookings if _overlaps(b, segment)]
        mine = next((b for b in taken if b.user_id == caller_id), None)
        capacity = venue.capacity
        spots_left = max(capacity - len(taken), 0)
        blocked = segment.kind == "blocked"
        state = slot_state(
            blocked=blocked,
            is_mine=mine is not None,
            past=is_past(segment, now, settings),
            spots_left=spots_left,
            capacity=capacity,
            quota_blocker=quota_blocker,
        )
        slots.append(
            SlotOut(
                start=segment.start,
                end=segment.end,
                capacity=capacity,
                booked_count=len(taken),
                spots_left=spots_left,
                state=state,
                is_mine=mine is not None,
                my_booking_id=str(mine.id) if mine is not None else None,
                block_reason=segment.block_reason if blocked else None,
            )
        )
    return VenueSlotsOut(venue_id=venue.id, name=venue.name, capacity=venue.capacity, slots=slots)


async def list_sports(session: AsyncSession) -> list[SportOut]:
    """Active sports by name with their active courts. A read; nothing to commit."""
    return [
        SportOut(
            id=sport.id,
            name=sport.name,
            daily_quota_override=sport.daily_quota_override,
            slot_duration_override=sport.slot_duration_override,
            venues=[VenueOut(id=v.id, name=v.name, capacity=v.capacity) for v in venues],
        )
        for sport, venues in await sports_repo.list_active_sports_with_venues(session)
    ]


def _check_window(day: date, today: date, advance_days: int) -> None:
    # Compare day counts rather than computing today + advance_days, which overflows past
    # 9999-12-31 for a large setting (the column only checks >= 0).
    if not 0 <= (day - today).days <= advance_days:
        raise ApiError(400, ErrorCode.INVALID_WINDOW, WINDOW_MESSAGE.format(days=advance_days))


async def get_slot_grid(
    session: AsyncSession,
    settings: SystemSettings,
    user: User,
    sport_id: int,
    day: date | None,
    now: datetime,
) -> SlotGridOut:
    """The availability grid of one active sport for ``day`` (default: today in IST).

    ``404 NOT_FOUND`` for an unknown or inactive sport, ``400 INVALID_WINDOW`` for a date outside
    ``[today_ist, today_ist + advance_booking_days]``. ``now`` is the server's IST clock.
    """
    now = to_ist(now)
    sport: Sport | None = await sports_repo.get_active_sport(session, sport_id)
    if sport is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "We couldn't find that sport.")
    day = day or now.date()
    _check_window(day, now.date(), settings.advance_booking_days)

    venues = await sports_repo.list_active_venues(session, sport.id)
    out: list[VenueSlotsOut] = []
    if venues:
        venue_ids = [v.id for v in venues]
        blocks = await blocks_repo.list_for_day(session, venue_ids, day)
        confirmed = await bookings_repo.list_confirmed_for_venues_on_day(session, venue_ids, day)
        usage = await load_day_usage(session, user, day)
        snapshot = SettingsSnapshot.from_row(settings)
        for venue in venues:
            segments = build_day_segments(
                day,
                snapshot,
                sport.slot_duration_override,
                [BlockSpan.from_model(b) for b in blocks if b.venue_id == venue.id],
            )
            out.append(
                build_venue_slots(
                    venue,
                    segments,
                    [b for b in confirmed if b.venue_id == venue.id],
                    caller_id=user.id,
                    now=now,
                    settings=snapshot,
                    quota_blocker=blocker_for_usage(settings, user, venue, sport, usage),
                )
            )
    return SlotGridOut(date=day, server_time=now, sport_id=sport.id, venues=out)
