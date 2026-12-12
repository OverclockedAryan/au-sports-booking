"""Unit tests for slot state precedence and per-slot counts (no database); booking-engine.md §1."""

import uuid
from datetime import datetime, time, timedelta

import pytest

from app.core.time import IST
from app.models.enums import BookingStatus
from app.models.sport import Venue
from app.repositories.bookings import DayBooking
from app.schemas.booking import SlotState
from app.services.quota import QuotaBlocker
from app.services.slot_grid import build_venue_slots, slot_state
from app.services.slots import Segment, SettingsSnapshot

SETTINGS = SettingsSnapshot(time(8), time(20), 60, 15)
ME = uuid.uuid4()
OTHER = uuid.uuid4()
NOW = datetime(2026, 12, 14, 7, tzinfo=IST)


def at(h: int, m: int = 0) -> datetime:
    return datetime(2026, 12, 14, h, m, tzinfo=IST)


def state(
    *,
    blocked: bool = False,
    is_mine: bool = False,
    past: bool = False,
    spots_left: int = 2,
    capacity: int = 4,
    blocker: QuotaBlocker | None = None,
) -> SlotState:
    return slot_state(
        blocked=blocked,
        is_mine=is_mine,
        past=past,
        spots_left=spots_left,
        capacity=capacity,
        quota_blocker=blocker,
    )


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"blocked": True}, "blocked"),
        ({"is_mine": True}, "mine"),
        ({"past": True}, "past"),
        ({"spots_left": 0}, "full"),
        ({"blocker": "daily"}, "limit"),
        ({"spots_left": 1}, "last"),
        ({"spots_left": 3}, "open"),
    ],
)
def test_one_state_per_row(kwargs: dict[str, object], expected: str) -> None:
    assert state(**kwargs) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        # blocked beats mine, full, past, limit
        ({"blocked": True, "is_mine": True, "spots_left": 0, "past": True}, "blocked"),
        ({"blocked": True, "blocker": "daily"}, "blocked"),
        # mine beats past, full, limit
        ({"is_mine": True, "past": True}, "mine"),
        ({"is_mine": True, "spots_left": 0, "blocker": "daily"}, "mine"),
        # past beats full and limit
        ({"past": True, "spots_left": 0}, "past"),
        ({"past": True, "blocker": "per_court"}, "past"),
        # full beats limit
        ({"spots_left": 0, "blocker": "max_courts"}, "full"),
        # limit beats last
        ({"spots_left": 1, "blocker": "daily"}, "limit"),
    ],
)
def test_precedence(kwargs: dict[str, object], expected: str) -> None:
    assert state(**kwargs) == expected  # type: ignore[arg-type]


def test_last_needs_a_shared_court() -> None:
    assert state(capacity=1, spots_left=1) == "open"
    assert state(capacity=2, spots_left=1) == "last"


def test_whole_court_is_only_open_or_full() -> None:
    assert state(capacity=1, spots_left=1) == "open"
    assert state(capacity=1, spots_left=0) == "full"


def booking(
    user_id: uuid.UUID,
    start: datetime,
    end: datetime | None = None,
    venue_id: int = 1,
) -> DayBooking:
    return DayBooking(
        uuid.uuid4(),
        user_id,
        venue_id,
        1,
        start,
        end or start + timedelta(hours=1),
        BookingStatus.CONFIRMED,
    )


def grid(
    capacity: int,
    bookings: list[DayBooking],
    segments: list[Segment] | None = None,
    blocker: QuotaBlocker | None = None,
    now: datetime = NOW,
) -> list[tuple[int, int, str]]:
    segs = segments or [Segment(at(16), at(17), "bookable"), Segment(at(17), at(18), "bookable")]
    venue = Venue(id=1, sport_id=1, name="Court 1", capacity=capacity)
    out = build_venue_slots(
        venue, segs, bookings, caller_id=ME, now=now, settings=SETTINGS, quota_blocker=blocker
    )
    return [(s.booked_count, s.spots_left, s.state) for s in out.slots]


def test_counts_and_last() -> None:
    bookings = [booking(OTHER, at(16)) for _ in range(3)]

    assert grid(4, bookings)[0] == (3, 1, "last")


def test_lowered_capacity_never_negative() -> None:
    bookings = [booking(OTHER, at(16)) for _ in range(3)]

    assert grid(2, bookings)[0] == (3, 0, "full")


def test_raised_capacity_opens_spots() -> None:
    bookings = [booking(OTHER, at(16)), booking(OTHER, at(16))]

    assert grid(4, bookings)[0] == (2, 2, "open")


def test_kept_booking_counts_in_every_slot_it_overlaps() -> None:
    kept = booking(OTHER, at(16, 30), at(17, 30))

    assert grid(1, [kept]) == [(1, 0, "full"), (1, 0, "full")]


def test_booking_ending_at_slot_start_does_not_count() -> None:
    assert grid(1, [booking(OTHER, at(15), at(16))])[0] == (0, 1, "open")


def test_blocked_segment_carries_reason_and_beats_everything() -> None:
    seg = Segment(at(16), at(17), "blocked", "Practice")
    venue = Venue(id=1, sport_id=1, name="Court 1", capacity=1)

    out = build_venue_slots(
        venue,
        [seg],
        [booking(ME, at(16))],
        caller_id=ME,
        now=NOW,
        settings=SETTINGS,
        quota_blocker="daily",
    )

    slot = out.slots[0]
    assert (slot.state, slot.block_reason, slot.is_mine) == ("blocked", "Practice", True)


def test_mine_sets_only_the_callers_own_booking_id() -> None:
    mine = booking(ME, at(16))
    other = booking(OTHER, at(17))
    venue = Venue(id=1, sport_id=1, name="Court 1", capacity=4)
    segs = [Segment(at(16), at(17), "bookable"), Segment(at(17), at(18), "bookable")]

    out = build_venue_slots(
        venue, segs, [mine, other], caller_id=ME, now=NOW, settings=SETTINGS, quota_blocker=None
    )

    first, second = out.slots
    assert (first.state, first.my_booking_id) == ("mine", str(mine.id))
    assert (second.is_mine, second.my_booking_id, second.booked_count) == (False, None, 1)


def test_past_slot_and_walk_in_cutoff() -> None:
    # 16:46 is 14 minutes before the 17:00 end: past; 16:45 is exactly the cutoff: still open.
    assert grid(1, [], now=at(16, 46))[0][2] == "past"
    assert grid(1, [], now=at(16, 45))[0][2] == "open"


def test_no_show_style_free_spot_is_open_until_cutoff_then_past() -> None:
    # A NO_SHOW is not CONFIRMED so it is never passed in: the spot is simply free.
    assert grid(1, [], now=at(16, 30))[0] == (0, 1, "open")
    assert grid(1, [], now=at(16, 50))[0] == (0, 1, "past")


def test_quota_blocker_shows_limit_on_other_slots_but_not_mine() -> None:
    result = grid(1, [booking(ME, at(16))], blocker="daily")

    assert [r[2] for r in result] == ["mine", "limit"]
