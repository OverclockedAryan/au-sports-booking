"""The staff Today board: ``GET /admin/bookings/today`` (#63).

Staff-only: players are named here, as on the roster (business-rules.md Rule 8 "Privacy"). The
slots carry the roster's slot fields (``app.schemas.roster.RosterSlot``) except the court fields
and ``server_time``, which the board gives once per court and once per response. ``players`` are
``TodayPlayer``: the part of the roster's ``RosterPlayer`` that the board cells, the name search
and the no-show / undo actions need, so the board stays small enough to poll every ~10 s. Email,
programme, admission year, ``created_at`` and ``no_show_by_name`` come from
``GET /admin/bookings/roster``, which the roster panel calls. Every field is declared and filled
in one by one by ``app.services.today_board``, never copied from an ORM row. All datetimes are
IST (``+05:30``).
"""

import uuid
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict

from app.schemas.roster import RosterStatus

__all__ = ["TodayBoard", "TodayPlayer", "TodaySlot", "TodayVenue"]


class _ResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TodayPlayer(_ResponseModel):
    """One ``CONFIRMED`` or ``NO_SHOW`` booking in a board slot: a subset of ``RosterPlayer``.

    Same values and order as the roster's players for the same court and slot.
    """

    booking_id: uuid.UUID
    user_id: uuid.UUID
    full_name: str | None
    initials: str
    spot_no: int
    status: RosterStatus
    no_show_at: datetime | None


class TodaySlot(_ResponseModel):
    """One slot (bookable or blocked segment) of one court, as ``GET /admin/bookings/roster``.

    The values equal the roster's for the same court and ``start``; ``players`` are trimmed to
    ``TodayPlayer``.
    """

    start: datetime
    end: datetime
    capacity: int
    booked_count: int
    spots_left: int
    no_show_count: int
    block_reason: str | None
    no_show_allowed_from: datetime
    is_now: bool
    is_past: bool
    players: list[TodayPlayer]


class TodayVenue(_ResponseModel):
    """One court on the board with every slot of the date, in time order.

    ``is_active`` is false when the court or its sport is closed (such a court is listed only
    for games played, or no-shows, before it closed).
    """

    venue_id: int
    venue_name: str
    sport_id: int
    sport_name: str
    capacity: int
    is_active: bool
    slots: list[TodaySlot]


class TodayBoard(_ResponseModel):
    """``GET /admin/bookings/today``: every court and slot of one IST date with its players.

    ``now_slot_start`` is the earliest ``start`` of a slot with ``is_now`` (the "Now" column),
    ``null`` outside opening hours, on another date or with no courts.
    """

    date: date
    server_time: datetime
    now_slot_start: datetime | None
    venues: list[TodayVenue]
