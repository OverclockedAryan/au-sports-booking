"""The staff Today board: ``GET /admin/bookings/today`` (#63).

Staff-only: players are named here, as on the roster (business-rules.md Rule 8 "Privacy"). The
slots carry the roster's slot fields (``app.schemas.roster.RosterSlot``) except the court fields
and ``server_time``, which the board gives once per court and once per response. Each
``TodayPlayer`` is the full roster ``RosterPlayer`` shape, so the same poll supplies the board,
roster panel and mobile sheet. Every field is declared and filled in one by one by
``app.services.today_board``, never copied from an ORM row. All datetimes are IST (``+05:30``).
"""

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict

from app.schemas.roster import RosterPlayer

__all__ = ["TodayBoard", "TodayPlayer", "TodaySlot", "TodayVenue"]


class _ResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TodayPlayer(RosterPlayer):
    """A full roster player in a board slot, with the same fields and values as ``/roster``."""


class TodaySlot(_ResponseModel):
    """One slot (bookable or blocked segment) of one court, as ``GET /admin/bookings/roster``.

    The values and full player details equal the roster's for the same court and ``start``.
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
