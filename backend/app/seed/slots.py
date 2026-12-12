"""Which slots the dev seed books around "now" (pure functions, no database).

Slots are cut from the opening hours like the booking engine does (booking-engine.md §1, business
rules Rule 1): ``slot_duration_mins`` steps from ``opening_time``, plus a shorter final slot when at
least ``walk_in_cutoff_mins`` long. The dev seed ignores per-sport slot overrides (the placeholder
sports have none) and blocks (its bookings stay off the courts it blocks).
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from app.core.time import IST, to_ist


@dataclass(frozen=True)
class Slot:
    """A half-open ``[start, end)`` window in IST."""

    start: datetime
    end: datetime

    @property
    def day(self) -> date:
        """The IST date of ``start`` (a booking's ``booking_date``)."""
        return self.start.date()


@dataclass(frozen=True)
class SeedTimes:
    """The slots the dev seed books, decided once from "now" (IST)."""

    today: date
    # The first two slots that have not started yet, today or (when fewer than two are left
    # today) tomorrow.
    upcoming: tuple[Slot, Slot]
    # The latest slot that started at least no_show_after_mins ago, today or else yesterday.
    no_show: Slot
    # The latest slot that has ended, today or else yesterday.
    ended: Slot

    @property
    def upcoming_day(self) -> date:
        """The IST date of the upcoming bookings."""
        return self.upcoming[0].day

    @property
    def upcoming_is_tomorrow(self) -> bool:
        """True when fewer than two slots were left today."""
        return self.upcoming_day != self.today


def day_slots(
    day: date,
    *,
    opening: time,
    closing: time,
    slot_mins: int,
    walk_in_cutoff_mins: int,
) -> list[Slot]:
    """Every slot of ``day`` in order; a short final slot only if ``>= walk_in_cutoff_mins``."""
    if slot_mins <= 0:
        raise ValueError("slot_mins must be positive.")
    step = timedelta(minutes=slot_mins)
    min_final = timedelta(minutes=walk_in_cutoff_mins)
    start = datetime.combine(day, opening, tzinfo=IST)
    close = datetime.combine(day, closing, tzinfo=IST)
    slots: list[Slot] = []
    while start < close:
        end = min(start + step, close)
        if end - start < step and end - start < min_final:
            break
        slots.append(Slot(start, end))
        start = end
    return slots


def plan_seed_times(
    now: datetime,
    *,
    opening: time,
    closing: time,
    slot_mins: int,
    walk_in_cutoff_mins: int,
    no_show_after_mins: int,
) -> SeedTimes | None:
    """Pick the dev seed's slots around ``now``; ``None`` if the hours give no usable slots.

    ``now`` must be timezone-aware; it is converted to IST.
    """
    now = to_ist(now)
    today = now.date()

    def slots_of(day: date) -> list[Slot]:
        return day_slots(
            day,
            opening=opening,
            closing=closing,
            slot_mins=slot_mins,
            walk_in_cutoff_mins=walk_in_cutoff_mins,
        )

    yesterday_slots = slots_of(today - timedelta(days=1))
    today_slots = slots_of(today)

    upcoming = [slot for slot in today_slots if slot.start > now]
    if len(upcoming) < 2:
        upcoming = slots_of(today + timedelta(days=1))
    if len(upcoming) < 2 or not yesterday_slots:
        return None

    no_show_cutoff = now - timedelta(minutes=no_show_after_mins)
    started = [slot for slot in today_slots if slot.start <= no_show_cutoff]
    ended = [slot for slot in today_slots if slot.end <= now]
    return SeedTimes(
        today=today,
        upcoming=(upcoming[0], upcoming[1]),
        no_show=started[-1] if started else yesterday_slots[-1],
        ended=ended[-1] if ended else yesterday_slots[-1],
    )
