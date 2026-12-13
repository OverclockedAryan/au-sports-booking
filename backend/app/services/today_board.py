"""The staff Today board: ``GET /admin/bookings/today`` (#63, api-design.md "Today & Bookings").

Every court and slot of one IST date with counts, block reasons, no-show timing and players, so
the desktop board and the mobile Now / Next / Later list need no other call (polled every ~10 s,
ADR-007). The slots and players are the roster's (#55,
``app.services.roster``), so a board cell always equals ``GET /admin/bookings/roster`` for the
same court and start; every board player carries the full ``RosterPlayer`` shape so the roster
panel and mobile sheet need no second request.

A fixed number of SQL statements, however many courts, slots and bookings: the courts (with the
``sport_id`` check, ``rosters_repo.list_board_courts``), their blocks and their bookings with the
players. With the session user and the ``system_settings`` row the request dependencies load, a
request costs at most five.

Read-only: no locks, no commit. Staff-only data: never log names or emails.
"""

from collections import defaultdict
from datetime import date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError, ErrorCode
from app.core.time import to_ist
from app.models.system_settings import SystemSettings
from app.repositories import rosters as rosters_repo
from app.schemas.roster import RosterPlayer, RosterSlot
from app.schemas.today_board import TodayBoard, TodayPlayer, TodaySlot, TodayVenue
from app.services.roster import build_rosters_for_courts

__all__ = ["DATE_OUT_OF_RANGE_MESSAGE", "UNKNOWN_SPORT_MESSAGE", "get_today_board"]

UNKNOWN_SPORT_MESSAGE = "We couldn't find that sport."
DATE_OUT_OF_RANGE_MESSAGE = "We can't show the board for that date. Pick an earlier date."


def _today_player(player: RosterPlayer) -> TodayPlayer:
    """Copy the complete roster player into the board's matching response schema."""
    return TodayPlayer(
        booking_id=player.booking_id,
        user_id=player.user_id,
        full_name=player.full_name,
        initials=player.initials,
        email=player.email,
        program=player.program,
        admission_year=player.admission_year,
        spot_no=player.spot_no,
        status=player.status,
        no_show_at=player.no_show_at,
        no_show_by_name=player.no_show_by_name,
        created_at=player.created_at,
    )


def _today_slot(slot: RosterSlot) -> TodaySlot:
    """The roster slot without court fields and ``server_time``, retaining full player details."""
    return TodaySlot(
        start=slot.start,
        end=slot.end,
        capacity=slot.capacity,
        booked_count=slot.booked_count,
        spots_left=slot.spots_left,
        no_show_count=slot.no_show_count,
        block_reason=slot.block_reason,
        no_show_allowed_from=slot.no_show_allowed_from,
        is_now=slot.is_now,
        is_past=slot.is_past,
        players=[_today_player(player) for player in slot.players],
    )


async def get_today_board(
    session: AsyncSession,
    settings: SystemSettings,
    now: datetime,
    *,
    day: date | None = None,
    sport_id: int | None = None,
) -> TodayBoard:
    """The Today board for ``day`` (default: today in IST), optionally for one sport.

    Any date is answered: a later one shows advance bookings and blocks, an earlier one what
    was played (with today's slot pattern, as the roster). Courts: every open court of an open
    sport, plus closed courts (or courts of a closed sport) with ``CONFIRMED`` or ``NO_SHOW``
    bookings that day, by sport name then court name. ``404 NOT_FOUND`` for an unknown
    ``sport_id`` (a closed sport is answered). ``422 VALIDATION_ERROR`` for a date so near the
    end of the calendar (``9999-12-31``) that a slot's ``no_show_allowed_from`` cannot be
    represented. ``now`` is the server's clock.
    """
    now = to_ist(now)
    day = now.date() if day is None else day
    board_courts = await rosters_repo.list_board_courts(session, day, sport_id=sport_id)
    if board_courts is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, UNKNOWN_SPORT_MESSAGE)
    try:
        rosters = await build_rosters_for_courts(
            session, [entry.court for entry in board_courts], day, now, settings=settings
        )
    except OverflowError:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, DATE_OUT_OF_RANGE_MESSAGE) from None

    slots: dict[int, list[TodaySlot]] = defaultdict(list)
    for (venue_id, _start), slot in rosters.items():  # each court's slots in time order
        slots[venue_id].append(_today_slot(slot))
    venues = [
        TodayVenue(
            venue_id=court.venue_id,
            venue_name=court.venue_name,
            sport_id=court.sport_id,
            sport_name=court.sport_name,
            capacity=court.capacity,
            is_active=is_active,
            slots=slots[court.venue_id],
        )
        for court, is_active in board_courts
    ]
    now_slot_start = min((slot.start for slot in rosters.values() if slot.is_now), default=None)
    return TodayBoard(date=day, server_time=now, now_slot_start=now_slot_start, venues=venues)
