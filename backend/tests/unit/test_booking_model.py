"""Booking model and BookingStatus without a database (#15).

The expected status values are a literal copy of ``BookingStatus`` in
frontend/src/lib/api/types.ts. The database CHECK list is compared with the enum in
tests/integration/test_bookings_table.py.
"""

from sqlalchemy import CheckConstraint, Index
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

import app.models  # noqa: F401  (registers the bookings table)
from app.db.base import Base
from app.models.enums import BookingStatus

# frontend/src/lib/api/types.ts: `export type BookingStatus = 'CONFIRMED' | ...`
FRONTEND_BOOKING_STATUS = {"CONFIRMED", "CANCELLED_BY_USER", "CANCELLED_BY_ADMIN", "NO_SHOW"}

_TABLE = Base.metadata.tables["bookings"]
_PG = postgresql.dialect()  # type: ignore[no-untyped-call]


def test_booking_status_matches_frontend() -> None:
    assert {status.value for status in BookingStatus} == FRONTEND_BOOKING_STATUS


def test_check_constraint_names() -> None:
    names = {c.name for c in _TABLE.constraints if isinstance(c, CheckConstraint)}
    assert names == {
        "ck_bookings_spot_no_min",
        "ck_bookings_status",
        "ck_bookings_no_show_at",
        "ck_bookings_time_order",
        "ck_bookings_admin_cancel_has_reason",
    }


def test_no_exclude_constraint_on_bookings() -> None:
    assert "EXCLUDE" not in str(CreateTable(_TABLE).compile(dialect=_PG))


def _index_ddl() -> dict[str, str]:
    return {
        str(index.name): " ".join(str(CreateIndex(index).compile(dialect=_PG)).split())
        for index in _TABLE.indexes
        if isinstance(index, Index)
    }


def test_indexes() -> None:
    assert _index_ddl() == {
        "uq_bookings_venue_start_user": (
            "CREATE UNIQUE INDEX uq_bookings_venue_start_user ON bookings "
            "(venue_id, start_time, user_id) WHERE status = 'CONFIRMED'"
        ),
        "uq_bookings_venue_start_spot": (
            "CREATE UNIQUE INDEX uq_bookings_venue_start_spot ON bookings "
            "(venue_id, start_time, spot_no) WHERE status = 'CONFIRMED'"
        ),
        "idx_bookings_user_date_sport": (
            "CREATE INDEX idx_bookings_user_date_sport ON bookings "
            "(user_id, booking_date, sport_id) WHERE status IN ('CONFIRMED', 'NO_SHOW')"
        ),
        "idx_bookings_venue_date": (
            "CREATE INDEX idx_bookings_venue_date ON bookings (venue_id, booking_date, status)"
        ),
    }


def test_status_defaults_to_confirmed() -> None:
    ddl = str(CreateTable(_TABLE).compile(dialect=_PG))
    assert "status VARCHAR(20) DEFAULT 'CONFIRMED' NOT NULL" in ddl
    default = _TABLE.c.status.default
    assert default is not None
    assert getattr(default, "arg", None) is BookingStatus.CONFIRMED
