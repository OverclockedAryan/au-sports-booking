"""Which slots the dev seed books around "now" (#20), with fixed IST times."""

from datetime import UTC, date, datetime, time, timedelta

import pytest

from app.core.time import IST
from app.seed.slots import SeedTimes, Slot, day_slots, plan_seed_times

DAY = date(2026, 12, 14)
YESTERDAY = DAY - timedelta(days=1)
TOMORROW = DAY + timedelta(days=1)


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


def _slot(day: date, hour: int) -> Slot:
    return Slot(_at(day, hour), _at(day, hour + 1))


def _times(now: datetime) -> SeedTimes | None:
    # The seeded defaults: 08:00-20:00, 60-minute slots, walk-in cutoff 15, no-show after 10.
    return plan_seed_times(
        now,
        opening=time(8, 0),
        closing=time(20, 0),
        slot_mins=60,
        walk_in_cutoff_mins=15,
        no_show_after_mins=10,
    )


def _plan(now: datetime) -> tuple[Slot, Slot, bool, Slot, Slot]:
    times = _times(now)
    assert times is not None
    assert times.today == DAY
    return (*times.upcoming, times.upcoming_is_tomorrow, times.no_show, times.ended)


def test_default_hours_give_twelve_hour_long_slots() -> None:
    slots = day_slots(
        DAY, opening=time(8, 0), closing=time(20, 0), slot_mins=60, walk_in_cutoff_mins=15
    )

    assert slots == [_slot(DAY, hour) for hour in range(8, 20)]
    assert all(slot.start.tzinfo is IST and slot.day == DAY for slot in slots)


def test_a_short_final_slot_is_kept_when_at_least_the_walk_in_cutoff() -> None:
    slots = day_slots(
        DAY, opening=time(8, 10), closing=time(20, 0), slot_mins=60, walk_in_cutoff_mins=15
    )

    assert len(slots) == 12
    assert slots[0] == Slot(_at(DAY, 8, 10), _at(DAY, 9, 10))
    assert slots[-1] == Slot(_at(DAY, 19, 10), _at(DAY, 20))


def test_a_short_final_slot_below_the_walk_in_cutoff_is_dropped() -> None:
    slots = day_slots(
        DAY, opening=time(8, 0), closing=time(20, 10), slot_mins=60, walk_in_cutoff_mins=15
    )

    assert slots[-1] == _slot(DAY, 19)


def test_slot_length_must_be_positive() -> None:
    with pytest.raises(ValueError, match="slot_mins"):
        day_slots(DAY, opening=time(8, 0), closing=time(20, 0), slot_mins=0, walk_in_cutoff_mins=15)


@pytest.mark.parametrize(
    ("hour", "minute", "expected"),
    [
        # Mid-afternoon: the next two slots today; the running slot started 20 minutes ago.
        (14, 20, (_slot(DAY, 15), _slot(DAY, 16), False, _slot(DAY, 14), _slot(DAY, 13))),
        # Two slots left: still today.
        (17, 59, (_slot(DAY, 18), _slot(DAY, 19), False, _slot(DAY, 17), _slot(DAY, 16))),
        # Only 19:00 left (18:00 has just started): fewer than two, so tomorrow.
        (18, 0, (_slot(TOMORROW, 8), _slot(TOMORROW, 9), True, _slot(DAY, 17), _slot(DAY, 17))),
        (18, 30, (_slot(TOMORROW, 8), _slot(TOMORROW, 9), True, _slot(DAY, 18), _slot(DAY, 17))),
        # None left after the last slot starts, or after closing.
        (19, 5, (_slot(TOMORROW, 8), _slot(TOMORROW, 9), True, _slot(DAY, 18), _slot(DAY, 18))),
        (21, 0, (_slot(TOMORROW, 8), _slot(TOMORROW, 9), True, _slot(DAY, 19), _slot(DAY, 19))),
        # Before opening: today's first slots; nothing has started or ended today, so yesterday.
        (7, 0, (_slot(DAY, 8), _slot(DAY, 9), False, _slot(YESTERDAY, 19), _slot(YESTERDAY, 19))),
        # 08:00 started only 5 minutes ago: too early for a no-show, so yesterday's last slot.
        (8, 5, (_slot(DAY, 9), _slot(DAY, 10), False, _slot(YESTERDAY, 19), _slot(YESTERDAY, 19))),
        # Exactly no_show_after_mins after the start counts ("at least 10 minutes ago").
        (8, 10, (_slot(DAY, 9), _slot(DAY, 10), False, _slot(DAY, 8), _slot(YESTERDAY, 19))),
        # A slot that ends exactly now has ended.
        (9, 0, (_slot(DAY, 10), _slot(DAY, 11), False, _slot(DAY, 8), _slot(DAY, 8))),
    ],
)
def test_slots_around_now(
    hour: int, minute: int, expected: tuple[Slot, Slot, bool, Slot, Slot]
) -> None:
    assert _plan(_at(DAY, hour, minute)) == expected


def test_now_in_another_time_zone_is_converted_to_ist() -> None:
    # 08:50 UTC = 14:20 IST.
    now = datetime(2026, 12, 14, 8, 50, tzinfo=UTC)

    assert _plan(now) == _plan(_at(DAY, 14, 20))


def test_upcoming_day_follows_the_first_upcoming_slot() -> None:
    times = _times(_at(DAY, 18, 30))

    assert times is not None
    assert times.upcoming_day == TOMORROW
    assert times.upcoming_is_tomorrow


def test_naive_now_is_rejected() -> None:
    with pytest.raises(ValueError, match="Naive"):
        _times(datetime(2026, 12, 14, 14, 20))  # noqa: DTZ001


def test_hours_without_a_usable_slot_give_none() -> None:
    times = plan_seed_times(
        _at(DAY, 14, 20),
        opening=time(8, 0),
        closing=time(8, 10),
        slot_mins=60,
        walk_in_cutoff_mins=15,
        no_show_after_mins=10,
    )

    assert times is None


# --- IST midnight and odd hours -------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        # 00:00:00 IST: the day has just begun, so today's first slots, yesterday's last.
        (
            _at(DAY, 0),
            (_slot(DAY, 8), _slot(DAY, 9), False, _slot(YESTERDAY, 19), _slot(YESTERDAY, 19)),
        ),
        # The same instant written in UTC (18:30 UTC the evening before).
        (
            datetime(2026, 12, 13, 18, 30, tzinfo=UTC),
            (_slot(DAY, 8), _slot(DAY, 9), False, _slot(YESTERDAY, 19), _slot(YESTERDAY, 19)),
        ),
        # One second before midnight IST is still DAY: the upcoming slots are tomorrow's.
        (
            datetime(2026, 12, 14, 23, 59, 59, tzinfo=IST),
            (_slot(TOMORROW, 8), _slot(TOMORROW, 9), True, _slot(DAY, 19), _slot(DAY, 19)),
        ),
        (
            datetime(2026, 12, 14, 18, 29, 59, tzinfo=UTC),
            (_slot(TOMORROW, 8), _slot(TOMORROW, 9), True, _slot(DAY, 19), _slot(DAY, 19)),
        ),
    ],
)
def test_slots_around_ist_midnight(
    now: datetime, expected: tuple[Slot, Slot, bool, Slot, Slot]
) -> None:
    assert _plan(now) == expected


def test_a_utc_date_that_differs_from_the_ist_date_uses_the_ist_one() -> None:
    # 20:00 UTC on the 13th is 01:30 IST on the 14th.
    times = _times(datetime(2026, 12, 13, 20, 0, tzinfo=UTC))

    assert times is not None
    assert times.today == DAY
    assert times.upcoming_day == DAY


@pytest.mark.parametrize(
    ("opening", "closing", "slot_mins", "cutoff", "expected_starts"),
    [
        # Exactly one slot fits the whole day.
        (time(0, 0), time(23, 59), 1439, 15, [time(0, 0)]),
        # A final slot of exactly the walk-in cutoff is kept.
        (time(8, 0), time(9, 15), 60, 15, [time(8, 0), time(9, 0)]),
        # One minute short of the cutoff is dropped.
        (time(8, 0), time(9, 14), 60, 15, [time(8, 0)]),
        # A cutoff of 0 keeps any remainder.
        (time(8, 0), time(9, 1), 60, 0, [time(8, 0), time(9, 0)]),
        # A slot longer than the opening hours still gives one (short) slot if long enough.
        (time(8, 0), time(8, 30), 60, 15, [time(8, 0)]),
    ],
)
def test_day_slots_edges(
    opening: time, closing: time, slot_mins: int, cutoff: int, expected_starts: list[time]
) -> None:
    slots = day_slots(
        DAY, opening=opening, closing=closing, slot_mins=slot_mins, walk_in_cutoff_mins=cutoff
    )

    assert [slot.start.timetz().replace(tzinfo=None) for slot in slots] == expected_starts
    assert all(slot.start.tzinfo is IST and slot.end.tzinfo is IST for slot in slots)
    assert all(slot.start < slot.end for slot in slots)
    assert all(slot.end <= datetime.combine(DAY, closing, tzinfo=IST) for slot in slots)


@pytest.mark.parametrize("slot_mins", [0, -60])
def test_plan_refuses_a_slot_length_that_is_not_positive(slot_mins: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        plan_seed_times(
            _at(DAY, 14, 20),
            opening=time(8, 0),
            closing=time(20, 0),
            slot_mins=slot_mins,
            walk_in_cutoff_mins=15,
            no_show_after_mins=10,
        )
