"""Unit tests for IST and UTC time helpers."""

from datetime import UTC, date, datetime, timedelta, timezone, tzinfo

import pytest
import time_machine

from app.core.time import IST, now_ist, now_utc, to_ist, today_ist


def test_to_ist_rejects_naive_datetime() -> None:
    naive = datetime(2026, 12, 11, 10, 0, 0)  # noqa: DTZ001

    with pytest.raises(ValueError, match="Naive datetime"):
        to_ist(naive)


def test_to_ist_converts_utc_datetime() -> None:
    utc_dt = datetime(2026, 12, 11, 18, 45, 0, tzinfo=UTC)
    ist_dt = to_ist(utc_dt)

    assert ist_dt.tzinfo == IST
    assert ist_dt.year == 2026
    assert ist_dt.month == 12
    assert ist_dt.day == 12
    assert ist_dt.hour == 0
    assert ist_dt.minute == 15


def test_today_ist_rolls_over_at_1845_utc() -> None:
    with time_machine.travel(datetime(2026, 12, 11, 18, 45, 0, tzinfo=UTC), tick=False):
        assert today_ist() == date(2026, 12, 12)
        current = now_ist()
        assert current.tzinfo == IST
        assert (current.hour, current.minute) == (0, 15)


def test_now_helpers_return_aware_datetimes() -> None:
    assert now_utc().tzinfo == UTC
    assert now_ist().tzinfo == IST


# --- Edges: IST midnight, fixed offset all year, odd tzinfo -----------------------------------


class _NoOffset(tzinfo):
    """A tzinfo that is set but knows no offset: still a naive datetime for arithmetic."""

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None


def test_to_ist_rejects_a_tzinfo_without_an_offset() -> None:
    with pytest.raises(ValueError, match="Naive datetime"):
        to_ist(datetime(2026, 12, 11, 10, 0, tzinfo=_NoOffset()))


@pytest.mark.parametrize(
    ("utc", "ist_date"),
    [
        (datetime(2026, 12, 11, 18, 29, 59, 999_999, tzinfo=UTC), date(2026, 12, 11)),
        (datetime(2026, 12, 11, 18, 30, 0, tzinfo=UTC), date(2026, 12, 12)),
        (datetime(2028, 2, 28, 18, 30, tzinfo=UTC), date(2028, 2, 29)),  # leap day
        (datetime(2026, 12, 31, 18, 30, tzinfo=UTC), date(2027, 1, 1)),  # new year
    ],
)
def test_today_ist_flips_exactly_at_ist_midnight(utc: datetime, ist_date: date) -> None:
    with time_machine.travel(utc, tick=False):
        assert today_ist() == ist_date


@pytest.mark.parametrize("month", range(1, 13))
def test_ist_is_a_fixed_plus_0530_offset_all_year(month: int) -> None:
    # No DST in India: every month has the same offset, so a slot never shifts by an hour.
    moment = to_ist(datetime(2026, month, 15, 12, 0, tzinfo=UTC))

    assert moment.utcoffset() == timedelta(hours=5, minutes=30)


@pytest.mark.parametrize(
    "offset", [timedelta(hours=-12), timedelta(hours=14), timedelta(hours=5, minutes=45)]
)
def test_to_ist_keeps_the_instant_from_any_offset(offset: timedelta) -> None:
    source = datetime(2026, 12, 11, 23, 59, tzinfo=timezone(offset))

    converted = to_ist(source)

    assert converted == source  # same instant
    assert converted.tzinfo == IST
