"""Unit tests for the staff Home's pure helpers (no database); #62, booking-engine.md §1.

The endpoint itself is tested against PostgreSQL in tests/integration/test_admin_home_api.py.
"""

import uuid
from datetime import date, datetime, time, timedelta

import pytest

from app.core.time import IST
from app.models.enums import BookingStatus
from app.models.sport import Sport, Venue
from app.repositories.admin_blocks import UpcomingBlock
from app.repositories.bookings import DayBooking
from app.services.slots import BlockSpan, SettingsSnapshot
from app.services.staff_home import (
    CourtDay,
    access_ending_last_day,
    build_court_days,
    group_upcoming_blocks,
    spot_totals,
    starting_soon,
    upcoming_block_item,
)

SETTINGS = SettingsSnapshot(time(8), time(20), 60, 15)
DAY = date(2026, 12, 11)


def at(h: int, m: int = 0, s: int = 0, day: int = 11) -> datetime:
    return datetime(2026, 12, day, h, m, s, tzinfo=IST)


def court(
    venue_id: int,
    capacity: int,
    *,
    blocks: tuple[tuple[datetime, datetime], ...] = (),
    booked: tuple[datetime, ...] = (),
    slot_mins: int | None = None,
) -> CourtDay:
    sport = Sport(id=1, name="Badminton", slot_duration_override=slot_mins)
    venue = Venue(id=venue_id, sport_id=1, name=f"Court {venue_id}", capacity=capacity)
    spans = [(venue_id, BlockSpan(start, end, "Practice", at(7))) for start, end in blocks]
    bookings = [
        DayBooking(uuid.uuid4(), uuid.uuid4(), venue_id, 1, start, end, BookingStatus.CONFIRMED)
        for start in booked
        for end in [at(start.hour + 1)]
    ]
    (day,) = build_court_days(DAY, SETTINGS, [(sport, venue)], spans, bookings)
    return day


# --- starting_soon --------------------------------------------------------------------------


def test_starting_soon_is_none_without_courts() -> None:
    assert starting_soon([], at(10)) is None


def test_a_split_slot_after_a_block_is_the_next_start_for_its_court() -> None:
    """Block 16:15-16:45 splits 16:00-17:00 into two bookable pieces (booking-engine.md §1); at
    16:05 the next start is 16:45 on that court, before the 17:00 slots of the others."""
    split = court(1, 4, blocks=((at(16, 15), at(16, 45)),))
    plain = court(2, 4)

    soon = starting_soon([split, plain], at(16, 5))

    assert soon is not None
    assert soon.start == at(16, 45)
    assert [(slot.venue_id, slot.end) for slot in soon.slots] == [(1, at(17))]


def test_starting_soon_counts_games_players_and_free_spots() -> None:
    courts = [court(1, 4, booked=(at(16), at(16))), court(2, 1, booked=(at(16),)), court(3, 2)]

    soon = starting_soon(courts, at(15, 50))

    assert soon is not None
    assert [(s.booked_count, s.spots_left) for s in soon.slots] == [(2, 2), (1, 0), (0, 2)]
    assert (soon.games, soon.players, soon.spots_free) == (2, 3, 4)


# --- spot_totals ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "free"),
    [
        # 15 minutes left in 15:00-16:00: still bookable (Rule 3), so its 4 spots are free.
        (at(15, 45), 5 * 4 - 1),
        # 14:59 left: over.
        (at(15, 45, 1), 4 * 4 - 1),
    ],
)
def test_free_spots_follow_the_walk_in_cutoff(now: datetime, free: int) -> None:
    courts = [court(1, 4, booked=(at(16),))]

    assert spot_totals(courts, now, SETTINGS) == (12 * 4, free)


def test_offered_spots_leave_out_blocked_slots_but_keep_past_ones() -> None:
    courts = [court(1, 4, blocks=((at(9), at(10)),)), court(2, 1)]

    # 14 minutes before closing: the last slot is over too.
    offered, free = spot_totals(courts, at(19, 46), SETTINGS)

    assert offered == 11 * 4 + 12 * 1
    assert free == 0


# --- upcoming blocks ------------------------------------------------------------------------


def row(
    venue: str,
    *,
    reason: str = "Practice",
    start: datetime | None = None,
    series: uuid.UUID | None = None,
    sport: str = "Badminton",
) -> UpcomingBlock:
    start = start or at(16, day=13)
    return UpcomingBlock(
        id=uuid.uuid4(),
        recurrence_group_id=series,
        block_date=start.date(),
        start_time=start,
        end_time=at(start.hour + 2, day=start.day),
        reason=reason,
        venue_id=1,
        venue_name=venue,
        sport_name=sport,
    )


def test_rows_with_the_same_date_times_and_reason_make_one_item() -> None:
    first = row("Court 1")
    second = row("Court 2")
    other_reason = row("Court 3", reason="WSP")
    later = row("Court 1", start=at(16, day=14))

    groups = group_upcoming_blocks([first, second, other_reason, later])

    assert groups == [[first, second], [other_reason], [later]]


def test_an_item_names_each_court_and_counts_each_student_once() -> None:
    series = uuid.uuid4()
    rows = [
        row("Court 1", series=series),
        row("Table 1", series=series, sport="Table tennis"),
    ]
    ana, ben = uuid.uuid4(), uuid.uuid4()
    cancelled = {rows[0].id: frozenset({ana}), rows[1].id: frozenset({ana, ben})}

    item = upcoming_block_item(rows, cancelled)

    assert item.block_ids == [r.id for r in rows]
    assert item.venue_names == ["Badminton · Court 1", "Table tennis · Table 1"]
    assert item.recurrence_group_id == series
    assert item.students_notified == 2
    assert item.block_date == date(2026, 12, 13)
    assert (item.start, item.end) == (at(16, day=13), at(18, day=13))
    assert item.start.utcoffset() == timedelta(hours=5, minutes=30)


@pytest.mark.parametrize(
    "series",
    [(None, None), (uuid.uuid4(), None), (uuid.uuid4(), uuid.uuid4())],
    ids=["one-off", "one-off-and-series", "two-series"],
)
def test_an_item_has_a_series_only_when_every_row_shares_it(
    series: tuple[uuid.UUID | None, uuid.UUID | None],
) -> None:
    rows = [row("Court 1", series=series[0]), row("Court 2", series=series[1])]

    item = upcoming_block_item(rows, {})

    assert item.recurrence_group_id is None
    assert item.students_notified == 0


def test_the_access_ending_window_never_overflows() -> None:
    assert access_ending_last_day(DAY, 30) == date(2027, 1, 10)
    assert access_ending_last_day(DAY, 0) == DAY
    assert access_ending_last_day(DAY, 10**9) == date.max
