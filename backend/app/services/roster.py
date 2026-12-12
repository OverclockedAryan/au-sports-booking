"""Staff rosters: who is playing in each slot of a court (#55); reused by the Today board (#63).

``build_rosters(session, venue_ids, day, now)`` returns every slot of the given courts on one IST
date, keyed by ``(venue_id, start)``. The slots are the bookable **and** blocked segments of the
slot generator (#49, ``app.services.slots``), so the roster, ``GET /slots`` and ``POST /bookings``
always agree on where slots start. Each value is a ``RosterSlot``: counts, block reason,
no-show timing, ``is_now`` / ``is_past`` and the players.

The number of SQL statements is fixed, whatever the number of courts, slots and bookings:

1. ``system_settings`` (skipped when the caller passes ``settings=``),
2. the courts with their sports (``rosters_repo.list_courts``),
3. the courts' ``admin_blocks`` for the date,
4. the courts' ``CONFIRMED`` and ``NO_SHOW`` bookings for the date, joined with the players,
   their programmes and the staff member who marked each no-show.

``build_rosters_for_courts`` does the same for courts the caller has already loaded, skipping
statement 2. The Today board (``app.services.today_board``) loads its courts with
``rosters_repo.list_board_courts`` and calls it::

    rosters = await build_rosters_for_courts(session, courts, day, now, settings=settings)
    for (venue_id, start), slot in rosters.items():
        ...  # courts in the order of ``courts``, each court's slots in time order

``get_roster`` is ``GET /admin/bookings/roster``: one court, one slot.

Read-only: no locks, no commit. Staff-only data (business-rules.md Rule 8 "Privacy"): never log
names or emails, and never hand these models to a student-facing endpoint.
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError, ErrorCode
from app.core.time import to_ist
from app.models.enums import BookingStatus
from app.models.system_settings import SystemSettings
from app.repositories import admin_blocks as blocks_repo
from app.repositories import rosters as rosters_repo
from app.repositories.rosters import RosterBooking, RosterCourt
from app.repositories.system_settings import get_system_settings
from app.schemas.roster import RosterPlayer, RosterProgram, RosterSlot, RosterStatus
from app.services.slots import BlockSpan, Segment, SettingsSnapshot, build_day_segments

__all__ = [
    "UNKNOWN_COURT_MESSAGE",
    "UNKNOWN_SLOT_MESSAGE",
    "RosterKey",
    "build_rosters",
    "build_rosters_for_courts",
    "get_roster",
    "initials_for",
]

UNKNOWN_COURT_MESSAGE = "We couldn't find that court."
UNKNOWN_SLOT_MESSAGE = "We couldn't find that slot."

type RosterKey = tuple[int, datetime]
"""``(venue_id, slot start in IST)``."""

_STATUS: dict[BookingStatus, RosterStatus] = {
    BookingStatus.CONFIRMED: "CONFIRMED",
    BookingStatus.NO_SHOW: "NO_SHOW",
}


def initials_for(full_name: str | None, email: str) -> str:
    """Avatar initials: first letter of the first and of the last word of ``full_name``.

    Upper-case. A one-word name gives one letter (as ``frontend/src/lib/initials.ts`` does); no
    name (a blank one included) gives the first letter of ``email``.
    """
    words = (full_name or "").split()
    if not words:
        return email[:1].upper() or "?"
    letters = words[0][0] if len(words) == 1 else words[0][0] + words[-1][0]
    return letters.upper()


def _overlaps(booking: RosterBooking, segment: Segment) -> bool:
    """Half-open overlap, as ``booked_count`` in ``GET /slots``: touching is not overlapping."""
    return booking.start_time < segment.end and booking.end_time > segment.start


def _confirmed_order(booking: RosterBooking) -> tuple[int, datetime, datetime, uuid.UUID]:
    # spot_no can repeat only for bookings kept from before a change of slot length.
    return (booking.spot_no, booking.start_time, booking.created_at, booking.booking_id)


def _no_show_order(booking: RosterBooking) -> tuple[datetime, uuid.UUID]:
    # ck_bookings_no_show_at guarantees no_show_at on a NO_SHOW; created_at only satisfies mypy.
    return (booking.no_show_at or booking.created_at, booking.booking_id)


def _player(booking: RosterBooking) -> RosterPlayer:
    program = (
        RosterProgram(id=booking.program_id, name=booking.program_name)
        if booking.program_id is not None and booking.program_name is not None
        else None
    )
    return RosterPlayer(
        booking_id=booking.booking_id,
        user_id=booking.user_id,
        full_name=booking.full_name,
        initials=initials_for(booking.full_name, booking.email),
        email=booking.email,
        program=program,
        admission_year=booking.admission_year,
        spot_no=booking.spot_no,
        status=_STATUS[booking.status],
        no_show_at=to_ist(booking.no_show_at) if booking.no_show_at is not None else None,
        no_show_by_name=booking.no_show_by_name,
        created_at=to_ist(booking.created_at),
    )


def _slot(
    court: RosterCourt,
    segment: Segment,
    bookings: Sequence[RosterBooking],
    *,
    now: datetime,
    no_show_after: timedelta,
) -> RosterSlot:
    """One segment of one court with its players; ``bookings`` are the court's for the day."""
    taken = [b for b in bookings if _overlaps(b, segment)]
    confirmed = sorted(
        (b for b in taken if b.status == BookingStatus.CONFIRMED), key=_confirmed_order
    )
    no_shows = sorted((b for b in taken if b.status == BookingStatus.NO_SHOW), key=_no_show_order)
    blocked = segment.kind == "blocked"
    return RosterSlot(
        venue_id=court.venue_id,
        venue_name=court.venue_name,
        sport_id=court.sport_id,
        sport_name=court.sport_name,
        start=segment.start,
        end=segment.end,
        capacity=court.capacity,
        booked_count=len(confirmed),
        spots_left=max(court.capacity - len(confirmed), 0),
        no_show_count=len(no_shows),
        block_reason=segment.block_reason if blocked else None,
        no_show_allowed_from=segment.start + no_show_after,
        is_now=segment.start <= now < segment.end,
        is_past=segment.end <= now,
        server_time=now,
        players=[_player(b) for b in (*confirmed, *no_shows)],
    )


async def build_rosters_for_courts(
    session: AsyncSession,
    courts: Sequence[RosterCourt],
    day: date,
    now: datetime,
    *,
    settings: SystemSettings | None = None,
) -> dict[RosterKey, RosterSlot]:
    """``build_rosters`` for courts the caller has already loaded, without the courts query.

    ``courts`` come from ``rosters_repo.list_courts`` or ``list_board_courts``. Courts in the
    order given, each court's slots in time order. At most three statements (settings unless
    passed, blocks, bookings), however many courts, slots and bookings; none for an empty
    ``courts``. Raises ``OverflowError`` as ``build_rosters`` does.
    """
    if not courts:
        return {}
    now = to_ist(now)
    if settings is None:
        settings = await get_system_settings(session)
    court_ids = [court.venue_id for court in courts]
    blocks: dict[int, list[BlockSpan]] = defaultdict(list)
    for block in await blocks_repo.list_for_day(session, court_ids, day):
        blocks[block.venue_id].append(BlockSpan.from_model(block))
    bookings: dict[int, list[RosterBooking]] = defaultdict(list)
    for booking in await rosters_repo.list_roster_bookings(session, court_ids, day):
        bookings[booking.venue_id].append(booking)

    snapshot = SettingsSnapshot.from_row(settings)
    no_show_after = timedelta(minutes=settings.no_show_after_mins)
    rosters: dict[RosterKey, RosterSlot] = {}
    for court in courts:
        segments = build_day_segments(
            day, snapshot, court.slot_duration_override, blocks[court.venue_id]
        )
        for segment in segments:
            rosters[(court.venue_id, segment.start)] = _slot(
                court,
                segment,
                bookings[court.venue_id],
                now=now,
                no_show_after=no_show_after,
            )
    return rosters


async def build_rosters(
    session: AsyncSession,
    venue_ids: Iterable[int],
    day: date,
    now: datetime,
    *,
    settings: SystemSettings | None = None,
) -> dict[RosterKey, RosterSlot]:
    """Every slot of the courts ``venue_ids`` on the IST date ``day``, with players.

    Keys are ``(venue_id, start)`` with ``start`` in IST. The dict lists the courts in the order
    of ``venue_ids`` (duplicates once, unknown ids left out) and each court's slots in time order.
    Inactive courts and courts of inactive sports are included. Slots follow the current
    settings, so a past date shows today's slot pattern.

    ``now`` is the server's clock (``is_now``, ``is_past``, ``server_time``). Pass the request's
    ``settings`` row to save a query; otherwise it is loaded (never cached across requests).
    At most four SQL statements, however many courts, slots and bookings (see the module
    docstring); none for an empty ``venue_ids``.

    Raises ``OverflowError`` only when a slot start plus ``no_show_after_mins`` passes the end of
    the calendar (``9999-12-31``); callers that take the date from a request must map it.
    """
    wanted = list(dict.fromkeys(venue_ids))
    if not wanted:
        return {}
    by_id = {court.venue_id: court for court in await rosters_repo.list_courts(session, wanted)}
    courts = [by_id[venue_id] for venue_id in wanted if venue_id in by_id]
    return await build_rosters_for_courts(session, courts, day, now, settings=settings)


async def get_roster(
    session: AsyncSession,
    venue_id: int,
    start: datetime,
    now: datetime,
    *,
    settings: SystemSettings | None = None,
) -> RosterSlot:
    """``GET /admin/bookings/roster``: the roster of the slot of ``venue_id`` starting at ``start``.

    ``start`` must be timezone-aware (any zone) and equal the start of a bookable or blocked
    segment that the slot generator makes for the court on ``start``'s IST date. ``404 NOT_FOUND``
    for an unknown court, and for any ``start`` that is not such a segment start (including one
    that cannot be placed on the calendar at all). Inactive courts are answered.
    """
    courts = await rosters_repo.list_courts(session, [venue_id])
    if not courts:
        raise ApiError(404, ErrorCode.NOT_FOUND, UNKNOWN_COURT_MESSAGE)
    try:
        start_ist = to_ist(start)
        rosters = await build_rosters_for_courts(
            session, courts, start_ist.date(), now, settings=settings
        )
    except OverflowError:
        # A valid ISO timestamp at the very edge of the calendar (year 1 or 9999) whose IST time,
        # or start + no_show_after_mins, leaves the datetime range: no slot can start there.
        raise ApiError(404, ErrorCode.NOT_FOUND, UNKNOWN_SLOT_MESSAGE) from None
    slot = rosters.get((venue_id, start_ist))
    if slot is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, UNKNOWN_SLOT_MESSAGE)
    return slot
