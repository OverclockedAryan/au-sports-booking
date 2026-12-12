"""Response schemas for ``GET /sports`` and ``GET /slots`` (api-design.md "Student Booking").

Every field is declared explicitly and nothing is built from an ORM row, so no other student's
name, email, programme or id can leak into a student-facing response (security.md "Privacy
between students"). Counts only.
"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

SlotState = Literal["open", "last", "full", "mine", "blocked", "limit", "past"]


class VenueOut(BaseModel):
    """An active court in ``GET /sports``."""

    id: int
    name: str
    capacity: int


class SportOut(BaseModel):
    """An active sport with its overrides and active courts (``GET /sports``)."""

    id: int
    name: str
    daily_quota_override: int | None
    slot_duration_override: int | None
    venues: list[VenueOut]


class SlotOut(BaseModel):
    """One slot of one court: live counts and the caller's own state."""

    start: datetime
    end: datetime
    capacity: int
    booked_count: int
    spots_left: int
    state: SlotState
    is_mine: bool
    my_booking_id: str | None
    block_reason: str | None


class VenueSlotsOut(BaseModel):
    """One active court with its slots in time order."""

    venue_id: int
    name: str
    capacity: int
    slots: list[SlotOut]


class SlotGridOut(BaseModel):
    """``GET /slots``: the availability grid for one sport and date."""

    date: date
    server_time: datetime
    sport_id: int
    venues: list[VenueSlotsOut]
