"""Response of ``GET /admin/home``: the staff Home's cards and today's numbers (#62).

api-design.md "Home & Numbers". Every key is always present: a card the caller's role cannot act
on is ``null`` (``ids_waiting`` without ``review_ids``, ``upcoming_blocks`` without
``block_courts``), and so is ``starting_soon`` when no slot starts later today. Aggregates only:
counts, court names and block reasons, never a student's name, email or id. Times are IST.
"""

import uuid
from datetime import date, datetime

from pydantic import BaseModel


class IdsWaitingOut(BaseModel):
    """The ID check waiting queue: ``PENDING`` students with both ID photos on file."""

    count: int
    oldest_waiting_since: datetime | None


class StartingSoonSlotOut(BaseModel):
    """One open (not blocked) slot of an active court that starts at ``starting_soon.start``."""

    venue_id: int
    venue_name: str
    sport_id: int
    sport_name: str
    end: datetime
    capacity: int
    booked_count: int
    spots_left: int


class StartingSoonOut(BaseModel):
    """The next slot start after now, today: every court's slot then, with totals."""

    start: datetime
    games: int
    players: int
    spots_free: int
    slots: list[StartingSoonSlotOut]


class UpcomingBlockOut(BaseModel):
    """One block, or several block rows with the same date, times and reason (a multi-court
    block), shown as one item."""

    block_ids: list[uuid.UUID]
    recurrence_group_id: uuid.UUID | None
    block_date: date
    start: datetime
    end: datetime
    reason: str
    venue_names: list[str]
    students_notified: int | None
    """Always ``null`` for now: not available until block preemption (#58) records which block
    cancelled which booking."""


class UpcomingBlocksOut(BaseModel):
    """The next few blocks (at most 3 items) and how many there are in the next 7 days."""

    count_next_7_days: int
    items: list[UpcomingBlockOut]


class TodayNumbersOut(BaseModel):
    """Today's numbers (IST), shown to every staff role."""

    bookings_today: int
    bookings_same_weekday_last_week: int
    players_on_court_now: int
    courts_in_use_now: int
    courts_active: int
    no_shows_today: int
    cancellations_today: int
    spots_offered_today: int
    spots_free_today: int
    access_ending_soon: int


class StaffHomeOut(BaseModel):
    """``GET /admin/home``."""

    date: date
    server_time: datetime
    ids_waiting: IdsWaitingOut | None
    starting_soon: StartingSoonOut | None
    upcoming_blocks: UpcomingBlocksOut | None
    today: TodayNumbersOut
