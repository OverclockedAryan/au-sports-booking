"""Schemas for the student booking endpoints (api-design.md "Student Booking").

Responses for ``GET /sports``, ``GET /slots`` and ``POST /bookings``. Every field is declared
explicitly and nothing is built from an ORM row, so no other student's name, email, programme or
id can leak into a student-facing response (security.md "Privacy between students"). Counts only.
"""

import uuid
from datetime import date, datetime
from typing import Annotated, Final, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.models.enums import BookingStatus

SlotState = Literal["open", "last", "full", "mine", "blocked", "limit", "past"]

INT4_MIN: Final = -(2**31)
INT4_MAX: Final = 2**31 - 1
"""The range of a PostgreSQL ``integer`` (``venues.id``): an id outside it names no court."""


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


class BookingCreate(BaseModel):
    """``POST /bookings`` body. The client never sends ``spot_no``, ``user_id`` or ``booking_date``.

    Unknown fields are rejected (``422 VALIDATION_ERROR``) and both timestamps must carry a UTC
    offset; a naive one is rejected rather than guessed. ``venue_id`` must fit the ``integer``
    column, so an out-of-range id is a ``422`` instead of a database error; an id in range that
    names no court is still ``404 NOT_FOUND`` (the same bounds as ``GET /slots``' ``sport_id``).
    """

    model_config = ConfigDict(extra="forbid")

    venue_id: Annotated[int, Field(ge=INT4_MIN, le=INT4_MAX)]
    start_time: AwareDatetime
    end_time: AwareDatetime


class BookingOut(BaseModel):
    """One booking plus its slot's counts. Reused by ``GET /me/bookings`` and cancel (#52, #53).

    Timestamps are IST (``+05:30``). ``capacity`` and ``booked_count`` are counts only; no other
    student's data is ever included.
    """

    id: uuid.UUID
    user_id: uuid.UUID
    venue_id: int
    venue_name: str
    sport_id: int
    sport_name: str
    booking_date: date
    start_time: datetime
    end_time: datetime
    status: BookingStatus
    spot_no: int
    cancellation_reason: str | None
    created_at: datetime
    capacity: int
    booked_count: int
