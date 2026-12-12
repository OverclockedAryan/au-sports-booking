"""``POST /api/v1/bookings`` (#51) against PostgreSQL with a frozen clock.

Clock: Monday 2026-12-14 07:00 IST; default hours 08:00-20:00, 60-minute slots, walk-in cutoff 15,
same-day booking only, quota 1 per sport. Concurrency tests are #59; here only sequential
double-submit and last-spot cases.
"""

import logging
import uuid
from datetime import date, datetime, time, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.core.time import IST
from app.models import AuditLog, Booking, EmailOutbox, Sport, Venue
from app.models.enums import BookingStatus, QuotaScope, Role, VerificationStatus
from app.repositories import bookings as bookings_repo
from tests.conftest import ClientAs, FreezeTime
from tests.factories import (
    make_block,
    make_booking,
    make_settings,
    make_sport,
    make_staff,
    make_student,
    make_venue,
)

pytestmark = pytest.mark.db

NOW = "2026-12-14T07:00:00+05:30"
URL = "/api/v1/bookings"
BOOKING_KEYS = {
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


def at(h: int, m: int = 0, day: int = 14) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=IST)


@pytest.fixture(autouse=True)
async def _clock_and_settings(frozen_time: FreezeTime, db_session: AsyncSession) -> None:
    frozen_time(NOW)
    await make_settings(db_session)  # the documented defaults; tests override per case


async def court(session: AsyncSession, capacity: int = 1, sport: Sport | None = None) -> Venue:
    return await make_venue(session, sport or await make_sport(session), capacity=capacity)


async def book(
    client: httpx.AsyncClient,
    venue: Venue,
    start: datetime,
    end: datetime | None = None,
) -> httpx.Response:
    end = end or start + timedelta(hours=1)
    return await client.post(
        URL,
        json={
            "venue_id": venue.id,
            "start_time": start.isoformat(),
            "end_time": end.isoformat(),
        },
    )


async def confirmed_count(session: AsyncSession, venue: Venue) -> int:
    """``CONFIRMED`` bookings on ``venue`` (any time)."""
    stmt = select(func.count()).where(
        Booking.venue_id == venue.id, Booking.status == BookingStatus.CONFIRMED
    )
    return int((await session.execute(stmt)).scalar_one())


def assert_error(resp: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    body: dict[str, Any] = resp.json()
    assert body["error_code"] == code, body
    return body


# --- Happy path and privacy ----------------------------------------------------------------


async def test_books_spot_one_then_two_with_counts_and_exact_keys(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session, capacity=4)
    first = await make_student(db_session)
    second = await make_student(db_session)

    resp = await book(client_as(first), venue, at(9))
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert set(body) == BOOKING_KEYS
    assert body["spot_no"] == 1
    assert body["booked_count"] == 1
    assert body["capacity"] == 4
    assert body["user_id"] == str(first.id)
    assert body["status"] == "CONFIRMED"
    assert body["booking_date"] == "2026-12-14"
    assert body["start_time"] == "2026-12-14T09:00:00+05:30"
    assert body["end_time"] == "2026-12-14T10:00:00+05:30"
    assert body["created_at"].endswith("+05:30")
    assert body["cancellation_reason"] is None
    assert resp.headers["cache-control"] == "no-store"

    resp = await book(client_as(second), venue, at(9))
    assert resp.status_code == 201, resp.text
    assert resp.json()["spot_no"] == 2
    assert resp.json()["booked_count"] == 2
    assert str(first.id) not in resp.text


async def test_client_cannot_send_server_derived_fields(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session)
    student = await make_student(db_session)
    payload = {
        "venue_id": venue.id,
        "start_time": at(9).isoformat(),
        "end_time": at(10).isoformat(),
    }
    for extra in ({"spot_no": 3}, {"user_id": str(student.id)}, {"booking_date": "2026-12-14"}):
        resp = await client_as(student).post(URL, json=payload | extra)
        assert_error(resp, 422, "VALIDATION_ERROR")


async def test_naive_timestamps_are_rejected(db_session: AsyncSession, client_as: ClientAs) -> None:
    venue = await court(db_session)
    student = await make_student(db_session)
    resp = await client_as(student).post(
        URL,
        json={
            "venue_id": venue.id,
            "start_time": "2026-12-14T09:00:00",
            "end_time": "2026-12-14T10:00:00",
        },
    )
    assert_error(resp, 422, "VALIDATION_ERROR")


# --- Access --------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY])
async def test_staff_caller_gets_forbidden_role(
    db_session: AsyncSession, client_as: ClientAs, role: Role
) -> None:
    venue = await court(db_session)
    staff = await make_staff(db_session, role=role)
    assert_error(await book(client_as(staff), venue, at(9)), 403, "FORBIDDEN_ROLE")
    assert await confirmed_count(db_session, venue) == 0


async def test_missing_csrf_header_is_refused(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session)
    client = client_as(await make_student(db_session))
    client.headers.pop("X-CSRF-Token")
    assert_error(await book(client, venue, at(9)), 403, "CSRF_FAILED")


async def test_unknown_court_is_404(db_session: AsyncSession, client_as: ClientAs) -> None:
    student = await make_student(db_session)
    resp = await client_as(student).post(
        URL,
        json={"venue_id": 999999, "start_time": at(9).isoformat(), "end_time": at(10).isoformat()},
    )
    assert_error(resp, 404, "NOT_FOUND")


# --- 403 ACCOUNT_UNVERIFIED ----------------------------------------------------------------


@pytest.mark.parametrize(
    "status",
    [VerificationStatus.PENDING, VerificationStatus.REVOKED, VerificationStatus.EXPIRED],
)
async def test_unverified_statuses_cannot_book(
    db_session: AsyncSession, client_as: ClientAs, status: VerificationStatus
) -> None:
    venue = await court(db_session)
    student = await make_student(db_session, status=status)
    assert_error(await book(client_as(student), venue, at(9)), 403, "ACCOUNT_UNVERIFIED")


async def test_student_without_id_photos_cannot_book(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session)
    student = await make_student(db_session, with_id_card=False, verified_until=date(2027, 6, 1))
    assert_error(await book(client_as(student), venue, at(9)), 403, "ACCOUNT_UNVERIFIED")


async def test_booking_after_verified_until_is_refused(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, advance_booking_days=3)
    venue = await court(db_session)
    student = await make_student(db_session, verified_until=date(2026, 12, 14))
    assert (await book(client_as(student), venue, at(9))).status_code == 201
    other = await make_student(db_session, verified_until=date(2026, 12, 14))
    assert_error(await book(client_as(other), venue, at(9, day=15)), 403, "ACCOUNT_UNVERIFIED")


async def test_unverified_is_checked_before_the_court(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    sport = await make_sport(db_session)
    inactive = await make_venue(db_session, sport, is_active=False)
    blocked = await make_venue(db_session, sport)
    await make_block(db_session, blocked, at(9), at(10))
    pending = await make_student(db_session, status=VerificationStatus.PENDING)
    client = client_as(pending)
    assert_error(await book(client, inactive, at(9)), 403, "ACCOUNT_UNVERIFIED")
    assert_error(await book(client, blocked, at(9)), 403, "ACCOUNT_UNVERIFIED")


# --- 409 SLOT_UNAVAILABLE ------------------------------------------------------------------


async def test_inactive_court_and_inactive_sport_are_unavailable(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    inactive_court = await make_venue(db_session, await make_sport(db_session), is_active=False)
    closed_sport = await make_sport(db_session, is_active=False)
    court_of_closed_sport = await make_venue(db_session, closed_sport)
    client = client_as(await make_student(db_session))
    assert_error(await book(client, inactive_court, at(9)), 409, "SLOT_UNAVAILABLE")
    assert_error(await book(client, court_of_closed_sport, at(9)), 409, "SLOT_UNAVAILABLE")


async def test_blocked_slot_is_unavailable_with_the_reason(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session)
    await make_block(db_session, venue, at(9), at(10), reason="Practice")
    body = assert_error(
        await book(client_as(await make_student(db_session)), venue, at(9)),
        409,
        "SLOT_UNAVAILABLE",
    )
    assert body["details"] == {"block_reason": "Practice"}
    assert "Practice" in body["message"]


# --- 400 INVALID_WINDOW --------------------------------------------------------------------


async def test_invalid_windows(db_session: AsyncSession, client_as: ClientAs) -> None:
    venue = await court(db_session)
    client = client_as(await make_student(db_session))
    cases = [
        (at(9, 30), at(10, 30)),  # misaligned
        (at(9), at(11)),  # two slots
        (at(9), at(9)),  # empty
        (at(10), at(9)),  # reversed
        (at(9, day=15), at(10, day=15)),  # tomorrow, advance_booking_days = 0
        (at(7), at(8)),  # before opening
        (at(6, day=13), at(7, day=13)),  # yesterday
    ]
    for start, end in cases:
        assert_error(await book(client, venue, start, end), 400, "INVALID_WINDOW")


async def test_walk_in_cutoff(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    venue = await court(db_session)
    student = await make_student(db_session)
    other = await make_student(db_session)
    frozen_time("2026-12-14T12:46:00+05:30")  # 14 minutes left of 12:00-13:00
    assert_error(await book(client_as(student), venue, at(12)), 400, "INVALID_WINDOW")
    frozen_time("2026-12-14T12:40:00+05:30")  # 20 minutes left
    assert (await book(client_as(other), venue, at(12))).status_code == 201


async def test_short_final_slot_and_sub_slot_after_a_block_are_bookable_and_count(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, opening_time=time(8, 10))
    sport = await make_sport(db_session)
    venue = await court(db_session, sport=sport)
    await make_block(db_session, venue, at(8, 10), at(9, 40))
    student = await make_student(db_session)
    client = client_as(student)

    resp = await book(client, venue, at(9, 40), at(10, 10))  # sub-slot left by the block
    assert resp.status_code == 201, resp.text
    # It used the student's quota of 1.
    other_court = await court(db_session, sport=sport)
    assert_error(await book(client, other_court, at(19, 10), at(20)), 409, "QUOTA_EXCEEDED")
    fresh = await make_student(db_session)
    assert (await book(client_as(fresh), venue, at(19, 10), at(20))).status_code == 201


# --- Duplicates, quota, capacity -----------------------------------------------------------


async def test_double_submit_is_already_booked(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session, capacity=4)
    client = client_as(await make_student(db_session))
    assert (await book(client, venue, at(9))).status_code == 201
    assert_error(await book(client, venue, at(9)), 409, "ALREADY_BOOKED_THIS_SLOT")
    count = await bookings_repo.count_confirmed_overlapping(db_session, venue.id, at(9), at(10))
    assert count == 1


async def test_per_sport_quota(db_session: AsyncSession, client_as: ClientAs) -> None:
    sport = await make_sport(db_session)
    a = await court(db_session, sport=sport)
    b = await court(db_session, sport=sport)
    client = client_as(await make_student(db_session))
    assert (await book(client, a, at(9))).status_code == 201
    assert_error(await book(client, b, at(11)), 409, "QUOTA_EXCEEDED")
    # Another sport has its own quota.
    assert (await book(client, await court(db_session), at(11))).status_code == 201


async def test_per_court_quota(db_session: AsyncSession, client_as: ClientAs) -> None:
    await make_settings(db_session, quota_scope=QuotaScope.PER_COURT)
    sport = await make_sport(db_session)
    a = await court(db_session, sport=sport)
    b = await court(db_session, sport=sport)
    client = client_as(await make_student(db_session))
    assert (await book(client, a, at(9))).status_code == 201
    assert_error(await book(client, a, at(11)), 409, "QUOTA_EXCEEDED")
    assert (await book(client, b, at(11))).status_code == 201


async def test_max_courts_per_day(db_session: AsyncSession, client_as: ClientAs) -> None:
    await make_settings(db_session, default_daily_quota=5, max_courts_per_day=1)
    sport = await make_sport(db_session)
    a = await court(db_session, sport=sport)
    b = await court(db_session, sport=sport)
    client = client_as(await make_student(db_session))
    assert (await book(client, a, at(9))).status_code == 201
    assert (await book(client, a, at(11))).status_code == 201
    assert_error(await book(client, b, at(13)), 409, "QUOTA_EXCEEDED")


async def test_last_spot_goes_to_the_first_booker(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session, capacity=1)
    first = await make_student(db_session)
    second = await make_student(db_session)
    assert (await book(client_as(first), venue, at(9))).status_code == 201
    assert_error(await book(client_as(second), venue, at(9)), 409, "SLOT_FULL")


async def set_status(session: AsyncSession, booking: Booking, status: BookingStatus) -> None:
    booking.status = status
    if status is BookingStatus.NO_SHOW:
        booking.no_show_at = at(9, 20)
    if status is BookingStatus.CANCELLED_BY_USER:
        booking.cancellation_reason = None
    await session.flush()


@pytest.mark.parametrize("freed", [BookingStatus.CANCELLED_BY_USER, BookingStatus.NO_SHOW])
async def test_freed_spot_number_is_reused(
    db_session: AsyncSession, client_as: ClientAs, freed: BookingStatus
) -> None:
    await make_settings(db_session, default_daily_quota=2)
    venue = await court(db_session, capacity=4)
    one = await make_booking(db_session, await make_student(db_session), venue, at(9))
    await make_booking(db_session, await make_student(db_session), venue, at(9))
    await set_status(db_session, one, freed)
    resp = await book(client_as(await make_student(db_session)), venue, at(9))
    assert resp.status_code == 201, resp.text
    assert resp.json()["spot_no"] == 1
    assert resp.json()["booked_count"] == 2


async def test_capacity_cut_keeps_old_spots_and_reuses_low_numbers(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session, capacity=2)
    holders = [await make_student(db_session) for _ in range(2)]
    three = await make_booking(db_session, holders[0], venue, at(9), spot_no=3)
    await make_booking(db_session, holders[1], venue, at(9), spot_no=4)
    client = client_as(await make_student(db_session))
    assert_error(await book(client, venue, at(9)), 409, "SLOT_FULL")
    await set_status(db_session, three, BookingStatus.CANCELLED_BY_USER)
    resp = await book(client, venue, at(9))
    assert resp.status_code == 201, resp.text
    assert resp.json()["spot_no"] == 1


# --- Database backstop ---------------------------------------------------------------------


async def test_unique_index_backstop_maps_to_409_never_500(
    db_session: AsyncSession, client_as: ClientAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_settings(db_session, default_daily_quota=5)
    venue = await court(db_session, capacity=4)
    holder = await make_student(db_session)
    await make_booking(db_session, holder, venue, at(9))  # spot 1
    await db_session.commit()

    async def no_user_booking(*_a: object, **_k: object) -> bool:
        return False

    async def nothing_counted(*_a: object, **_k: object) -> int:
        return 0

    async def no_spots_taken(*_a: object, **_k: object) -> set[int]:
        return set()

    monkeypatch.setattr(bookings_repo, "user_has_confirmed_overlapping", no_user_booking)
    monkeypatch.setattr(bookings_repo, "count_confirmed_overlapping", nothing_counted)
    monkeypatch.setattr(bookings_repo, "taken_spot_numbers", no_spots_taken)

    # Same spot, different student: uq_bookings_venue_start_spot.
    other = await make_student(db_session)
    await db_session.commit()
    assert_error(await book(client_as(other), venue, at(9)), 409, "SLOT_FULL")
    await db_session.rollback()
    await db_session.refresh(venue)
    await db_session.refresh(holder)

    # Same student, a free spot number: uq_bookings_venue_start_user.
    monkeypatch.setattr(bookings_repo, "lowest_free_spot", lambda *_a, **_k: 2)
    assert_error(await book(client_as(holder), venue, at(9)), 409, "ALREADY_BOOKED_THIS_SLOT")


# --- Attacks: malformed input never reaches the database as a 500 ---------------------------


@pytest.mark.parametrize("venue_id", [2**31, -(2**31) - 1, 10**30])
async def test_venue_id_outside_the_integer_column_is_a_validation_error(
    db_session: AsyncSession, client_as: ClientAs, venue_id: int
) -> None:
    """``venues.id`` is a 32-bit integer: a larger id is a 422, never a database error (500)."""
    student = await make_student(db_session)
    body = {"venue_id": venue_id, "start_time": at(9).isoformat(), "end_time": at(10).isoformat()}
    resp = await client_as(student).post(URL, json=body)
    assert_error(resp, 422, "VALIDATION_ERROR")


@pytest.mark.parametrize("venue_id", [0, -1, -(2**31), 2**31 - 1])
async def test_venue_id_in_range_that_names_no_court_is_404(
    db_session: AsyncSession, client_as: ClientAs, venue_id: int
) -> None:
    student = await make_student(db_session)
    body = {"venue_id": venue_id, "start_time": at(9).isoformat(), "end_time": at(10).isoformat()}
    resp = await client_as(student).post(URL, json=body)
    assert_error(resp, 404, "NOT_FOUND")


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("0001-01-01T00:00:00+14:00", "0001-01-01T01:00:00+14:00"),  # before year 1 in IST
        ("9999-12-31T23:00:00-12:00", "9999-12-31T23:30:00-12:00"),  # after year 9999 in IST
        ("2026-12-14T09:00:00+05:30", "9999-12-31T23:30:00-12:00"),  # only the end overflows
    ],
)
async def test_timestamps_that_overflow_in_ist_are_invalid_windows(
    db_session: AsyncSession, client_as: ClientAs, start: str, end: str
) -> None:
    """Valid ISO timestamps whose IST equivalent is outside year 1..9999: a 400, never a 500."""
    venue = await court(db_session)
    student = await make_student(db_session)
    body = {"venue_id": venue.id, "start_time": start, "end_time": end}
    assert_error(await client_as(student).post(URL, json=body), 400, "INVALID_WINDOW")


@pytest.mark.parametrize("days", [3_000_000, 999_999_999, 2**31 - 1])
async def test_a_huge_advance_window_setting_does_not_break_booking(
    db_session: AsyncSession, client_as: ClientAs, days: int
) -> None:
    """``advance_booking_days`` is only checked ``>= 0``; today + days may leave the date range."""
    await make_settings(db_session, advance_booking_days=days)
    venue = await court(db_session)
    client = client_as(await make_student(db_session))
    assert (await book(client, venue, at(9))).status_code == 201
    assert_error(await book(client, venue, at(9, day=13)), 400, "INVALID_WINDOW")  # yesterday


@pytest.mark.parametrize(
    "venue_id", ["abc", "", 1.5, None, [1], {"id": 1}, "1; DROP TABLE bookings"]
)
async def test_venue_id_of_the_wrong_type_is_a_validation_error(
    db_session: AsyncSession, client_as: ClientAs, venue_id: object
) -> None:
    student = await make_student(db_session)
    body = {"venue_id": venue_id, "start_time": at(9).isoformat(), "end_time": at(10).isoformat()}
    assert_error(await client_as(student).post(URL, json=body), 422, "VALIDATION_ERROR")


@pytest.mark.parametrize(
    "value",
    [
        "",
        "not a time",
        "2026-12-14T09:00:00+05:30\x00",
        "\uff12\uff10\uff12\uff16-12-14T09:00:00+05:30",  # full-width digits
        "2026-12-14T25:00:00+05:30",
        "2026-02-30T09:00:00+05:30",
        "2026-12-14T09:00:00+24:00",
        "9" * 10_000,
        None,
        [],
    ],
)
async def test_malformed_timestamps_are_validation_errors(
    db_session: AsyncSession, client_as: ClientAs, value: object
) -> None:
    venue = await court(db_session)
    student = await make_student(db_session)
    body = {"venue_id": venue.id, "start_time": value, "end_time": at(10).isoformat()}
    resp = await client_as(student).post(URL, json=body)
    assert_error(resp, 422, "VALIDATION_ERROR")
    assert await confirmed_count(db_session, venue) == 0


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"[]",
        b"null",
        b"not json",
        b'{"venue_id": 1, "start_time": "2026-12-14T09:00:00+05:30"}',  # end_time missing
        b'{"venue_id": 1, "venue_id": "x", "start_time": 1, "end_time": 2}',
    ],
)
async def test_missing_or_broken_bodies_are_validation_errors(
    db_session: AsyncSession, client_as: ClientAs, content: bytes
) -> None:
    client = client_as(await make_student(db_session))
    resp = await client.post(URL, content=content, headers={"Content-Type": "application/json"})
    assert_error(resp, 422, "VALIDATION_ERROR")


async def test_a_large_unknown_field_is_refused_without_echoing_it(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session)
    student = await make_student(db_session)
    secret = "x" * 100_000 + "planted-marker"
    body = {
        "venue_id": venue.id,
        "start_time": at(9).isoformat(),
        "end_time": at(10).isoformat(),
        "note": secret,
    }
    resp = await client_as(student).post(URL, json=body)
    assert_error(resp, 422, "VALIDATION_ERROR")
    assert "planted-marker" not in resp.text
    assert await confirmed_count(db_session, venue) == 0


@pytest.mark.parametrize("method", ["GET", "PUT", "PATCH", "DELETE"])
async def test_other_methods_are_not_allowed(
    db_session: AsyncSession, client_as: ClientAs, method: str
) -> None:
    client = client_as(await make_student(db_session))
    assert_error(await client.request(method, URL), 405, "METHOD_NOT_ALLOWED")


# --- Attacks: authentication, CSRF and identity -------------------------------------------


async def test_anonymous_caller_is_401_even_with_a_broken_body(
    db_session: AsyncSession, client: httpx.AsyncClient, test_config: AppConfig
) -> None:
    """No session cookie (from an allowed origin): 401 before the body is even looked at."""
    venue = await court(db_session)
    good = {"venue_id": venue.id, "start_time": at(9).isoformat(), "end_time": at(10).isoformat()}
    headers = {"Origin": test_config.CORS_ORIGINS[0]}
    for body in (good, {"venue_id": "x"}):
        resp = await client.post(URL, json=body, headers=headers)
        assert_error(resp, 401, "UNAUTHENTICATED")
    assert await confirmed_count(db_session, venue) == 0


async def test_another_students_csrf_token_or_a_foreign_origin_is_refused(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session)
    alice = client_as(await make_student(db_session))
    bob_token = client_as(await make_student(db_session)).headers["X-CSRF-Token"]
    body = {"venue_id": venue.id, "start_time": at(9).isoformat(), "end_time": at(10).isoformat()}
    for headers in (
        {"X-CSRF-Token": bob_token},
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
    ):
        assert_error(await alice.post(URL, json=body, headers=headers), 403, "CSRF_FAILED")
    assert await confirmed_count(db_session, venue) == 0


async def test_a_deleted_students_session_is_401(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session)
    student = await make_student(db_session)
    client = client_as(student)
    await db_session.delete(student)
    await db_session.flush()
    assert_error(await book(client, venue, at(9)), 401, "UNAUTHENTICATED")


async def test_the_booking_is_always_the_callers_own(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """IDOR: the server takes the user from the session; a user_id in the body is refused."""
    venue = await court(db_session, capacity=4)
    caller = await make_student(db_session)
    victim = await make_student(db_session)
    body = {
        "venue_id": venue.id,
        "start_time": at(9).isoformat(),
        "end_time": at(10).isoformat(),
        "user_id": str(victim.id),
    }
    assert_error(await client_as(caller).post(URL, json=body), 422, "VALIDATION_ERROR")
    resp = await book(client_as(caller), venue, at(9))
    assert resp.status_code == 201, resp.text
    assert resp.json()["user_id"] == str(caller.id)
    rows = (await db_session.scalars(select(Booking).where(Booking.venue_id == venue.id))).all()
    assert [r.user_id for r in rows] == [caller.id]


# --- Time edges ------------------------------------------------------------------------------


async def test_any_utc_offset_names_the_same_slot_and_the_answer_is_in_ist(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session)
    student = await make_student(db_session)
    body = {
        "venue_id": venue.id,
        "start_time": "2026-12-14T03:30:00Z",  # 09:00 IST
        "end_time": "2026-12-14T00:30:00-04:00",  # 04:30 UTC = 10:00 IST
    }
    resp = await client_as(student).post(URL, json=body)
    assert resp.status_code == 201, resp.text
    assert resp.json()["start_time"] == "2026-12-14T09:00:00+05:30"
    assert resp.json()["end_time"] == "2026-12-14T10:00:00+05:30"
    assert resp.json()["booking_date"] == "2026-12-14"


async def test_booking_date_is_the_ist_date_at_ist_midnight(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    """00:00-01:00 IST on the 14th is 18:30-19:30 UTC on the 13th; it belongs to the 14th."""
    await make_settings(db_session, opening_time=time(0, 0), closing_time=time(23, 0))
    venue = await court(db_session)
    student = await make_student(db_session)
    body = {
        "venue_id": venue.id,
        "start_time": "2026-12-13T18:30:00Z",
        "end_time": "2026-12-13T19:30:00Z",
    }
    frozen_time("2026-12-13T23:59:59+05:30")  # still the 13th: tomorrow is not bookable yet
    assert_error(await client_as(student).post(URL, json=body), 400, "INVALID_WINDOW")
    frozen_time("2026-12-14T00:00:00+05:30")
    resp = await client_as(student).post(URL, json=body)
    assert resp.status_code == 201, resp.text
    assert resp.json()["booking_date"] == "2026-12-14"
    assert resp.json()["start_time"] == "2026-12-14T00:00:00+05:30"
    booking = await db_session.get(Booking, uuid.UUID(resp.json()["id"]))
    assert booking is not None
    assert booking.booking_date == date(2026, 12, 14)


@pytest.mark.parametrize(
    ("clock", "status"),
    [
        ("2026-12-14T12:44:59+05:30", 201),  # 15 min 1 s left
        ("2026-12-14T12:45:00+05:30", 201),  # exactly the 15-minute cutoff
        ("2026-12-14T12:45:01+05:30", 400),  # one second too late
        ("2026-12-14T13:00:00+05:30", 400),  # the slot has ended
    ],
)
async def test_walk_in_cutoff_to_the_second(
    db_session: AsyncSession,
    client_as: ClientAs,
    frozen_time: FreezeTime,
    clock: str,
    status: int,
) -> None:
    venue = await court(db_session)
    student = await make_student(db_session)
    frozen_time(clock)
    resp = await book(client_as(student), venue, at(12))
    assert resp.status_code == status, resp.text
    if status == 400:
        assert resp.json()["error_code"] == "INVALID_WINDOW"


async def test_walk_in_cutoff_of_zero_allows_booking_until_the_end(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    await make_settings(db_session, walk_in_cutoff_mins=0)
    venue = await court(db_session)
    frozen_time("2026-12-14T12:59:59+05:30")
    assert (await book(client_as(await make_student(db_session)), venue, at(12))).status_code == 201


async def test_advance_window_boundary(db_session: AsyncSession, client_as: ClientAs) -> None:
    await make_settings(db_session, advance_booking_days=2)
    venue = await court(db_session)
    student = await make_student(db_session)
    assert (await book(client_as(student), venue, at(9, day=16))).status_code == 201
    other = await make_student(db_session)
    assert_error(await book(client_as(other), venue, at(9, day=17)), 400, "INVALID_WINDOW")


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (at(9).replace(microsecond=1), at(10)),
        (at(9), at(10).replace(second=1)),
        (at(9) - timedelta(minutes=1), at(10) - timedelta(minutes=1)),
        (at(9), at(9) + timedelta(days=1)),  # a whole day
        (at(19), at(20, day=15)),  # across midnight
    ],
)
async def test_windows_that_are_almost_a_slot_are_refused(
    db_session: AsyncSession, client_as: ClientAs, start: datetime, end: datetime
) -> None:
    venue = await court(db_session)
    client = client_as(await make_student(db_session))
    assert_error(await book(client, venue, start, end), 400, "INVALID_WINDOW")


async def test_sport_slot_length_override_decides_the_slots(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session, sport=await make_sport(db_session, slot_duration_override=30))
    client = client_as(await make_student(db_session))
    assert_error(await book(client, venue, at(9), at(10)), 400, "INVALID_WINDOW")
    assert (await book(client, venue, at(9), at(9, 30))).status_code == 201


# --- Verification edges --------------------------------------------------------------------


async def test_approved_student_past_verified_until_is_unverified(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """Stored APPROVED, but verified_until was yesterday (the sweep has not run): EXPIRED."""
    venue = await court(db_session)
    student = await make_student(db_session, verified_until=date(2026, 12, 13))
    assert_error(await book(client_as(student), venue, at(9)), 403, "ACCOUNT_UNVERIFIED")


async def test_approved_student_with_incomplete_onboarding_is_unverified(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session)
    student = await make_student(db_session, program=None)
    assert_error(await book(client_as(student), venue, at(9)), 403, "ACCOUNT_UNVERIFIED")


# --- Order of the checks (booking-engine.md section 2) -----------------------------------


async def test_window_shape_is_checked_before_the_court_exists(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    client = client_as(await make_student(db_session))
    body = {"venue_id": 999999, "start_time": at(10).isoformat(), "end_time": at(9).isoformat()}
    assert_error(await client.post(URL, json=body), 400, "INVALID_WINDOW")


async def test_unknown_court_is_checked_before_verification(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    pending = await make_student(db_session, status=VerificationStatus.PENDING)
    body = {"venue_id": 999999, "start_time": at(9).isoformat(), "end_time": at(10).isoformat()}
    assert_error(await client_as(pending).post(URL, json=body), 404, "NOT_FOUND")


async def test_a_block_is_reported_before_a_bad_window(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session)
    await make_block(db_session, venue, at(9), at(11), reason="Exams")
    client = client_as(await make_student(db_session))
    body = assert_error(await book(client, venue, at(9, 30), at(10, 30)), 409, "SLOT_UNAVAILABLE")
    assert body["details"] == {"block_reason": "Exams"}


async def test_holding_a_spot_in_a_full_slot_is_already_booked_not_full(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session, capacity=1)
    student = await make_student(db_session)
    await make_booking(db_session, student, venue, at(9))
    assert_error(await book(client_as(student), venue, at(9)), 409, "ALREADY_BOOKED_THIS_SLOT")


async def test_quota_is_checked_before_capacity(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    sport = await make_sport(db_session)
    a = await court(db_session, capacity=1, sport=sport)
    b = await court(db_session, capacity=1, sport=sport)
    student = await make_student(db_session)
    await make_booking(db_session, student, a, at(9))
    await make_booking(db_session, await make_student(db_session), b, at(11))  # b is full
    assert_error(await book(client_as(student), b, at(11)), 409, "QUOTA_EXCEEDED")


# --- Blocks ----------------------------------------------------------------------------------


async def test_blocks_that_only_touch_or_sit_on_another_court_do_not_stop_a_booking(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    sport = await make_sport(db_session)
    venue = await court(db_session, sport=sport)
    neighbour = await court(db_session, sport=sport)
    await make_block(db_session, venue, at(8), at(9))  # ends as the slot starts
    await make_block(db_session, venue, at(10), at(11))  # starts as the slot ends
    await make_block(db_session, neighbour, at(9), at(10))
    assert (await book(client_as(await make_student(db_session)), venue, at(9))).status_code == 201


async def test_mid_slot_block_leaves_sub_slots_and_refuses_the_whole_window(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, default_daily_quota=3)
    venue = await court(db_session, capacity=2)
    await make_block(db_session, venue, at(16, 15), at(16, 45), reason="Practice")
    client = client_as(await make_student(db_session))
    body = assert_error(await book(client, venue, at(16), at(17)), 409, "SLOT_UNAVAILABLE")
    assert body["details"] == {"block_reason": "Practice"}
    assert (await book(client, venue, at(16), at(16, 15))).status_code == 201
    assert (await book(client, venue, at(16, 45), at(17))).status_code == 201


async def test_remainder_absorbed_by_a_block_is_not_a_slot(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session)
    await make_block(db_session, venue, at(16), at(16, 50))
    client = client_as(await make_student(db_session))
    assert_error(await book(client, venue, at(16, 50), at(17)), 400, "INVALID_WINDOW")


# --- Quota edges -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("earlier", "expected"),
    [
        (BookingStatus.NO_SHOW, 409),  # a no-show keeps using quota
        (BookingStatus.CANCELLED_BY_USER, 201),  # a cancellation gives it back
        (BookingStatus.CANCELLED_BY_ADMIN, 201),
    ],
)
async def test_which_earlier_bookings_use_the_quota(
    db_session: AsyncSession, client_as: ClientAs, earlier: BookingStatus, expected: int
) -> None:
    sport = await make_sport(db_session)
    student = await make_student(db_session)
    await make_booking(
        db_session, student, await court(db_session, sport=sport), at(8), status=earlier
    )
    resp = await book(client_as(student), await court(db_session, sport=sport), at(11))
    assert resp.status_code == expected, resp.text
    if expected == 409:
        assert resp.json()["error_code"] == "QUOTA_EXCEEDED"


async def test_sport_quota_override_and_other_days(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, advance_booking_days=1)
    sport = await make_sport(db_session, daily_quota_override=2)
    venue = await court(db_session, capacity=4, sport=sport)
    student = await make_student(db_session)
    await make_booking(db_session, student, venue, at(9, day=13))  # yesterday: not today's quota
    client = client_as(student)
    assert (await book(client, venue, at(9))).status_code == 201
    assert (await book(client, venue, at(11))).status_code == 201
    body = assert_error(await book(client, venue, at(13)), 409, "QUOTA_EXCEEDED")
    assert "today" in body["message"]
    assert (await book(client, venue, at(9, day=15))).status_code == 201  # tomorrow: fresh quota


# --- Side effects and logging -------------------------------------------------------------


async def test_writes_exactly_one_row_and_no_audit_or_email(
    db_session: AsyncSession, client_as: ClientAs, caplog: pytest.LogCaptureFixture
) -> None:
    sport = await make_sport(db_session)
    venue = await court(db_session, capacity=4, sport=sport)
    student = await make_student(db_session)
    audits = (await db_session.execute(select(func.count()).select_from(AuditLog))).scalar_one()
    emails = (await db_session.execute(select(func.count()).select_from(EmailOutbox))).scalar_one()

    with caplog.at_level(logging.INFO, logger="app.services.bookings"):
        resp = await book(client_as(student), venue, at(9))
    assert resp.status_code == 201, resp.text

    rows = (await db_session.scalars(select(Booking).where(Booking.user_id == student.id))).all()
    assert len(rows) == 1
    row = rows[0]
    assert str(row.id) == resp.json()["id"]
    assert (row.venue_id, row.sport_id, row.spot_no) == (venue.id, sport.id, 1)
    assert row.status is BookingStatus.CONFIRMED
    assert row.booking_date == date(2026, 12, 14)
    assert row.created_at == datetime.fromisoformat(NOW)
    assert row.cancellation_reason is None and row.no_show_at is None
    assert (await db_session.execute(select(func.count()).select_from(AuditLog))).scalar_one() == (
        audits
    )
    assert (
        await db_session.execute(select(func.count()).select_from(EmailOutbox))
    ).scalar_one() == emails

    [record] = [r for r in caplog.records if r.getMessage() == "booking.created"]
    assert record.__dict__["booking_id"] == str(row.id)
    assert record.__dict__["venue_id"] == venue.id
    assert record.__dict__["user_id"] == str(student.id)
    assert record.__dict__["spot_no"] == 1
    assert student.email not in caplog.text
    assert student.full_name is not None and student.full_name not in caplog.text


async def test_refused_bookings_write_nothing(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await court(db_session, capacity=1)
    holder = await make_student(db_session)
    await make_booking(db_session, holder, venue, at(9))
    loser = await make_student(db_session)
    body = assert_error(await book(client_as(loser), venue, at(9)), 409, "SLOT_FULL")
    assert set(body) <= {"error_code", "message", "details"}
    assert str(holder.id) not in str(body) and holder.email not in str(body)
    assert await confirmed_count(db_session, venue) == 1
