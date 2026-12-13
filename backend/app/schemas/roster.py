"""Staff roster responses: ``GET /admin/bookings/roster`` (#55), reused by the Today board (#63).

Staff-only: with the Today board and History this is where players are named
(business-rules.md Rule 8 "Privacy"). Every field is declared here and filled in one by one by
``app.services.roster``, never copied from an ORM row, so no ID-card path or other column can slip
into the payload. All datetimes are IST (``+05:30``).
"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

__all__ = ["RosterPlayer", "RosterProgram", "RosterSlot", "RosterStatus"]

RosterStatus = Literal["CONFIRMED", "NO_SHOW"]
"""The statuses a roster lists; cancelled bookings are in History instead."""


class _ResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RosterProgram(_ResponseModel):
    """The player's programme (ADR-012: a name only, no duration)."""

    id: int
    name: str


class RosterPlayer(_ResponseModel):
    """One ``CONFIRMED`` or ``NO_SHOW`` booking overlapping the slot, with who holds it."""

    booking_id: uuid.UUID
    user_id: uuid.UUID
    full_name: str | None
    initials: str
    email: str
    program: RosterProgram | None
    admission_year: int | None
    spot_no: int
    status: RosterStatus
    no_show_at: datetime | None
    no_show_by_name: str | None
    created_at: datetime


class RosterSlot(_ResponseModel):
    """One court's slot (a bookable or blocked segment of the slot generator) and its players.

    ``booked_count`` counts ``CONFIRMED`` players only and ``no_show_count`` ``NO_SHOW`` ones;
    ``spots_left = max(capacity - booked_count, 0)``. ``players`` lists ``CONFIRMED`` by
    ``spot_no``, then ``NO_SHOW`` by ``no_show_at``.
    """

    venue_id: int
    venue_name: str
    sport_id: int
    sport_name: str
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
    server_time: datetime
    players: list[RosterPlayer]
