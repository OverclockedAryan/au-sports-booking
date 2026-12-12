"""``BookingCreate`` and ``BookingOut`` (``app/schemas/booking.py``, #51), no database."""

import uuid
from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.core.time import IST
from app.models.enums import BookingStatus
from app.schemas.booking import INT4_MAX, INT4_MIN, BookingCreate, BookingOut

START = "2026-12-14T09:00:00+05:30"
END = "2026-12-14T10:00:00+05:30"


def test_valid_body_keeps_the_offset_given() -> None:
    body = BookingCreate.model_validate(
        {"venue_id": 3, "start_time": "2026-12-14T03:30:00Z", "end_time": END}
    )
    assert body.venue_id == 3
    assert body.start_time == datetime(2026, 12, 14, 3, 30, tzinfo=UTC)
    assert body.start_time.utcoffset() == timedelta(0)
    assert body.end_time.utcoffset() == timedelta(hours=5, minutes=30)


@pytest.mark.parametrize("extra", ["spot_no", "user_id", "booking_date", "status", "sport_id"])
def test_server_derived_fields_are_forbidden(extra: str) -> None:
    with pytest.raises(ValidationError) as info:
        BookingCreate.model_validate(
            {"venue_id": 3, "start_time": START, "end_time": END, extra: 1}
        )
    assert info.value.errors()[0]["type"] == "extra_forbidden"


@pytest.mark.parametrize("field", ["start_time", "end_time"])
def test_naive_timestamps_are_refused(field: str) -> None:
    body = {"venue_id": 3, "start_time": START, "end_time": END, field: "2026-12-14T09:00:00"}
    with pytest.raises(ValidationError) as info:
        BookingCreate.model_validate(body)
    assert info.value.errors()[0]["type"] == "timezone_aware"


@pytest.mark.parametrize("missing", ["venue_id", "start_time", "end_time"])
def test_every_field_is_required(missing: str) -> None:
    body = {"venue_id": 3, "start_time": START, "end_time": END}
    del body[missing]
    with pytest.raises(ValidationError):
        BookingCreate.model_validate(body)


@pytest.mark.parametrize(
    ("venue_id", "ok"),
    [
        (1, True),
        (0, True),  # in range: the service answers 404 for an id that names no court
        (INT4_MIN, True),
        (INT4_MAX, True),
        (INT4_MIN - 1, False),
        (INT4_MAX + 1, False),
    ],
)
def test_venue_id_fits_the_integer_column(venue_id: int, ok: bool) -> None:
    body = {"venue_id": venue_id, "start_time": START, "end_time": END}
    if ok:
        assert BookingCreate.model_validate(body).venue_id == venue_id
    else:
        with pytest.raises(ValidationError):
            BookingCreate.model_validate(body)


def test_booking_out_has_exactly_the_documented_fields() -> None:
    assert set(BookingOut.model_fields) == {
        "id",
        "user_id",
        "venue_id",
        "venue_name",
        "sport_id",
        "sport_name",
        "booking_date",
        "start_time",
        "end_time",
        "status",
        "spot_no",
        "cancellation_reason",
        "created_at",
        "capacity",
        "booked_count",
    }


def test_booking_out_serialises_ist_times_with_their_offset() -> None:
    out = BookingOut(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        venue_id=3,
        venue_name="Court 1",
        sport_id=1,
        sport_name="Badminton",
        booking_date=date(2026, 12, 14),
        start_time=datetime(2026, 12, 14, 9, tzinfo=IST),
        end_time=datetime(2026, 12, 14, 10, tzinfo=IST),
        status=BookingStatus.CONFIRMED,
        spot_no=1,
        cancellation_reason=None,
        created_at=datetime(2026, 12, 14, 7, tzinfo=timezone(timedelta(hours=5, minutes=30))),
        capacity=4,
        booked_count=1,
    )
    data = out.model_dump(mode="json")
    assert data["start_time"] == "2026-12-14T09:00:00+05:30"
    assert data["created_at"] == "2026-12-14T07:00:00+05:30"
    assert data["status"] == "CONFIRMED"
    assert data["booking_date"] == "2026-12-14"
