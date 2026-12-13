"""``GET /api/v1/sports`` and ``GET /api/v1/slots`` (#50) against PostgreSQL with a frozen clock.

Clock: Monday 2026-12-14 07:00 IST; default hours 08:00-20:00, 60-minute slots, walk-in cutoff 15.
"""

import json
import re
from datetime import UTC, datetime, time
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_now
from app.core.time import IST
from app.models import Sport, User, Venue
from app.models.enums import BookingStatus, QuotaScope, Role, VerificationStatus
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
TODAY = "2026-12-14"
SLOTS = "/api/v1/slots"
SPORTS = "/api/v1/sports"

SLOT_KEYS = {
    "start",
    "end",
    "capacity",
    "booked_count",
    "spots_left",
    "state",
    "is_mine",
    "my_booking_id",
    "block_reason",
}
VENUE_KEYS = {"venue_id", "name", "capacity", "slots"}
GRID_KEYS = {"date", "server_time", "sport_id", "venues"}


def at(h: int, m: int = 0, day: int = 14) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=IST)


@pytest.fixture(autouse=True)
def _clock(frozen_time: FreezeTime) -> None:
    frozen_time(NOW)


async def grid(client: httpx.AsyncClient, sport: Sport, **params: Any) -> dict[str, Any]:
    resp = await client.get(SLOTS, params={"sport_id": sport.id, **params})
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


def slot_at(body: dict[str, Any], venue: Venue, hour: int) -> dict[str, Any]:
    court = next(v for v in body["venues"] if v["venue_id"] == venue.id)
    prefix = f"2026-12-14T{hour:02d}:00:00"
    return dict(next(s for s in court["slots"] if s["start"].startswith(prefix)))


async def court(
    session: AsyncSession, capacity: int = 1, sport: Sport | None = None, **fields: Any
) -> Venue:
    return await make_venue(
        session, sport or await make_sport(session), capacity=capacity, **fields
    )


# --- GET /sports ---------------------------------------------------------------------------


async def test_sports_lists_active_sports_by_name_with_active_courts(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    tennis = await make_sport(db_session, name="Tennis", slot_duration_override=45)
    badminton = await make_sport(db_session, name="Badminton", daily_quota_override=2)
    await make_sport(db_session, name="Chess", is_active=False)
    await make_venue(db_session, badminton, name="Court 2", capacity=1)
    await make_venue(db_session, badminton, name="Court 1", capacity=4)
    await make_venue(db_session, badminton, name="Court 3", is_active=False)
    student = await make_student(db_session, status=VerificationStatus.PENDING, with_id_card=False)

    resp = await client_as(student).get(SPORTS)

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert [s["name"] for s in body] == ["Badminton", "Tennis"]
    assert set(body[0]) == {
        "id",
        "name",
        "daily_quota_override",
        "slot_duration_override",
        "venues",
    }
    assert body[0]["id"] == badminton.id
    assert body[0]["daily_quota_override"] == 2
    assert body[0]["slot_duration_override"] is None
    assert [v["name"] for v in body[0]["venues"]] == ["Court 1", "Court 2"]
    assert all(set(v) == {"id", "name", "capacity"} for v in body[0]["venues"])
    assert body[1]["id"] == tennis.id
    assert body[1]["slot_duration_override"] == 45
    assert body[1]["venues"] == []


async def test_sports_requires_sign_in(client: httpx.AsyncClient) -> None:
    resp = await client.get(SPORTS)

    assert resp.status_code == 401
    assert resp.json()["error_code"] == "UNAUTHENTICATED"


# --- GET /slots: shape, errors, window -----------------------------------------------------


async def test_grid_shape_and_defaults(db_session: AsyncSession, client_as: ClientAs) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=4)
    student = await make_student(db_session)

    resp = await client_as(student).get(SLOTS, params={"sport_id": venue.sport_id})

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert set(body) == GRID_KEYS
    assert body["date"] == TODAY
    assert body["server_time"] == "2026-12-14T07:00:00+05:30"
    assert body["sport_id"] == venue.sport_id
    [court_out] = body["venues"]
    assert set(court_out) == VENUE_KEYS
    assert (court_out["venue_id"], court_out["name"], court_out["capacity"]) == (
        venue.id,
        venue.name,
        4,
    )
    slots = court_out["slots"]
    assert len(slots) == 12
    assert slots[0]["start"] == "2026-12-14T08:00:00+05:30"
    assert slots[0]["end"] == "2026-12-14T09:00:00+05:30"
    assert slots[-1]["end"] == "2026-12-14T20:00:00+05:30"
    assert all(set(s) == SLOT_KEYS for s in slots)
    assert slots[0] == {
        "start": "2026-12-14T08:00:00+05:30",
        "end": "2026-12-14T09:00:00+05:30",
        "capacity": 4,
        "booked_count": 0,
        "spots_left": 4,
        "state": "open",
        "is_mine": False,
        "my_booking_id": None,
        "block_reason": None,
    }


async def test_unapproved_student_can_view_the_grid(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session)
    student = await make_student(db_session, status=VerificationStatus.PENDING, with_id_card=False)

    body = await grid(client_as(student), await db_session.get_one(Sport, venue.sport_id))

    assert len(body["venues"]) == 1


async def test_unknown_and_inactive_sport_are_404(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    closed = await make_sport(db_session, is_active=False)
    await make_venue(db_session, closed)
    client = client_as(await make_student(db_session))

    for sport_id in (closed.id, 999_999):
        resp = await client.get(SLOTS, params={"sport_id": sport_id})
        assert resp.status_code == 404
        assert resp.json()["error_code"] == "NOT_FOUND"


async def test_date_outside_the_window_is_400(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, advance_booking_days=1)
    venue = await court(db_session)
    client = client_as(await make_student(db_session))

    for bad in ("2026-12-13", "2026-12-16"):
        resp = await client.get(SLOTS, params={"sport_id": venue.sport_id, "date": bad})
        assert resp.status_code == 400, bad
        assert resp.json()["error_code"] == "INVALID_WINDOW"
    for good in ("2026-12-14", "2026-12-15"):
        resp = await client.get(SLOTS, params={"sport_id": venue.sport_id, "date": good})
        assert resp.status_code == 200, good
        assert resp.json()["date"] == good


async def test_tomorrow_is_400_when_booking_is_same_day_only(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, advance_booking_days=0)
    venue = await court(db_session)

    resp = await client_as(await make_student(db_session)).get(
        SLOTS, params={"sport_id": venue.sport_id, "date": "2026-12-15"}
    )

    assert resp.status_code == 400


@pytest.mark.parametrize("days", [1_000_000_000, 2**31 - 1])
async def test_huge_advance_booking_days_does_not_crash_the_window_check(
    db_session: AsyncSession, client_as: ClientAs, days: int
) -> None:
    # The column only checks >= 0. The settings API (#69) refuses more than 30 days, but a value
    # written another way must still not crash the window check.
    await make_settings(db_session, advance_booking_days=days)
    venue = await court(db_session)
    client = client_as(await make_student(db_session))

    for good in (TODAY, "9999-12-31"):
        resp = await client.get(SLOTS, params={"sport_id": venue.sport_id, "date": good})
        assert resp.status_code == 200, resp.text
        assert resp.json()["date"] == good
    resp = await client.get(SLOTS, params={"sport_id": venue.sport_id, "date": "2026-12-13"})
    assert resp.status_code == 400
    assert resp.json()["error_code"] == "INVALID_WINDOW"


async def test_bad_parameters_are_rejected(db_session: AsyncSession, client_as: ClientAs) -> None:
    await make_settings(db_session)
    client = client_as(await make_student(db_session))

    assert (await client.get(SLOTS)).status_code == 422
    assert (await client.get(SLOTS, params={"sport_id": "abc"})).status_code == 422
    assert (await client.get(SLOTS, params={"sport_id": 1, "date": "tomorrow"})).status_code == 422


@pytest.mark.parametrize("sport_id", [2**31, -(2**31) - 1, 10**40])
async def test_sport_id_outside_the_integer_column_is_422_not_500(
    db_session: AsyncSession, client_as: ClientAs, sport_id: int
) -> None:
    await make_settings(db_session)
    client = client_as(await make_student(db_session))

    resp = await client.get(SLOTS, params={"sport_id": sport_id})

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("sport_id", [2**31 - 1, -(2**31), 0, -1])
async def test_sport_id_inside_the_integer_column_is_still_404(
    db_session: AsyncSession, client_as: ClientAs, sport_id: int
) -> None:
    await make_settings(db_session)
    client = client_as(await make_student(db_session))

    resp = await client.get(SLOTS, params={"sport_id": sport_id})

    assert resp.status_code == 404, resp.text
    assert resp.json()["error_code"] == "NOT_FOUND"


async def test_slots_requires_sign_in(client: httpx.AsyncClient) -> None:
    resp = await client.get(SLOTS, params={"sport_id": 1})

    assert resp.status_code == 401
    assert resp.json()["error_code"] == "UNAUTHENTICATED"


@pytest.mark.parametrize(
    "status",
    [VerificationStatus.PENDING, VerificationStatus.REVOKED, VerificationStatus.EXPIRED],
)
async def test_students_who_cannot_book_can_still_view_both_reads(
    db_session: AsyncSession, client_as: ClientAs, status: VerificationStatus
) -> None:
    await make_settings(db_session)
    venue = await court(db_session)
    client = client_as(await make_student(db_session, status=status))

    assert (await client.get(SPORTS)).status_code == 200
    resp = await client.get(SLOTS, params={"sport_id": venue.sport_id})
    assert resp.status_code == 200
    assert {s["state"] for s in resp.json()["venues"][0]["slots"]} == {"open"}


async def test_staff_can_read_the_grid_and_never_see_limit(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session)
    staff = await make_staff(db_session, role=Role.VIEW_ONLY)
    await make_booking(db_session, staff, venue, at(9))  # as if booked: still no quota for staff

    body = await grid(client_as(staff), await db_session.get_one(Sport, venue.sport_id))

    assert slot_at(body, venue, 10)["state"] == "open"


# --- GET /slots: counts and states ---------------------------------------------------------


async def test_court_without_bookings_or_blocks_is_open_and_other_sport_is_absent(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    sport = await make_sport(db_session)
    first = await make_venue(db_session, sport, name="Court 1", capacity=1)
    second = await make_venue(db_session, sport, name="Court 2", capacity=1)
    await make_venue(db_session, sport, name="Court 3", capacity=1, is_active=False)
    elsewhere = await court(db_session)
    student = await make_student(db_session)
    other = await make_student(db_session)
    await make_booking(db_session, other, elsewhere, at(9))

    body = await grid(client_as(student), sport)

    assert [v["venue_id"] for v in body["venues"]] == [first.id, second.id]
    assert all(s["booked_count"] == 0 for v in body["venues"] for s in v["slots"])


async def test_shared_court_counts_last_and_full(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=4)
    for _ in range(3):
        await make_booking(db_session, await make_student(db_session), venue, at(17))
    for _ in range(4):
        await make_booking(db_session, await make_student(db_session), venue, at(18))
    client = client_as(await make_student(db_session))

    body = await grid(client, await db_session.get_one(Sport, venue.sport_id))

    last = slot_at(body, venue, 17)
    assert (last["booked_count"], last["spots_left"], last["state"]) == (3, 1, "last")
    full = slot_at(body, venue, 18)
    assert (full["booked_count"], full["spots_left"], full["state"]) == (4, 0, "full")
    assert slot_at(body, venue, 19)["state"] == "open"


async def test_whole_court_is_open_or_full_never_last(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=1)
    await make_booking(db_session, await make_student(db_session), venue, at(9))
    client = client_as(await make_student(db_session))

    body = await grid(client, await db_session.get_one(Sport, venue.sport_id))

    states = {s["state"] for s in body["venues"][0]["slots"]}
    assert states == {"open", "full"}
    assert slot_at(body, venue, 9)["state"] == "full"
    assert slot_at(body, venue, 9)["spots_left"] == 0


async def test_mine_has_the_callers_booking_id(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, default_daily_quota=3)
    venue = await court(db_session, capacity=4)
    me = await make_student(db_session)
    other = await make_student(db_session)
    mine = await make_booking(db_session, me, venue, at(9))
    theirs = await make_booking(db_session, other, venue, at(10))

    body = await grid(client_as(me), await db_session.get_one(Sport, venue.sport_id))

    nine = slot_at(body, venue, 9)
    assert (nine["state"], nine["is_mine"], nine["my_booking_id"]) == ("mine", True, str(mine.id))
    ten = slot_at(body, venue, 10)
    assert (ten["state"], ten["is_mine"], ten["my_booking_id"]) == ("open", False, None)
    assert ten["booked_count"] == 1
    assert str(theirs.id) not in json.dumps(body)


async def test_blocked_slots_carry_the_reason(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session)
    await make_block(db_session, venue, at(16), at(18), reason="Practice")
    client = client_as(await make_student(db_session))

    body = await grid(client, await db_session.get_one(Sport, venue.sport_id))

    for hour in (16, 17):
        slot = slot_at(body, venue, hour)
        assert (slot["state"], slot["block_reason"]) == ("blocked", "Practice")
    assert slot_at(body, venue, 15)["block_reason"] is None
    assert slot_at(body, venue, 18)["state"] == "open"


async def test_blocked_beats_mine(db_session: AsyncSession, client_as: ClientAs) -> None:
    await make_settings(db_session)
    venue = await court(db_session)
    me = await make_student(db_session)
    await make_booking(db_session, me, venue, at(16))
    await make_block(db_session, venue, at(16), at(17), reason="Maintenance")

    body = await grid(client_as(me), await db_session.get_one(Sport, venue.sport_id))

    slot = slot_at(body, venue, 16)
    assert (slot["state"], slot["is_mine"]) == ("blocked", True)


async def test_past_rule_and_precedence(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    await make_settings(db_session, default_daily_quota=5)
    venue = await court(db_session, capacity=1)
    me = await make_student(db_session)
    await make_booking(db_session, await make_student(db_session), venue, at(9))  # full
    await make_booking(db_session, me, venue, at(10))  # mine
    sport = await db_session.get_one(Sport, venue.sport_id)

    frozen_time("2026-12-14T09:50:00+05:30")  # 10 min left of 09:00-10:00, 70 of 10:00-11:00
    body = await grid(client_as(me), sport)

    assert slot_at(body, venue, 8)["state"] == "past"
    assert slot_at(body, venue, 9)["state"] == "past"  # past beats full
    assert slot_at(body, venue, 10)["state"] == "mine"
    assert slot_at(body, venue, 11)["state"] == "open"


async def test_mine_beats_past(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    await make_settings(db_session, default_daily_quota=5)
    venue = await court(db_session)
    me = await make_student(db_session)
    await make_booking(db_session, me, venue, at(9))

    frozen_time("2026-12-14T09:50:00+05:30")
    body = await grid(client_as(me), await db_session.get_one(Sport, venue.sport_id))

    assert slot_at(body, venue, 9)["state"] == "mine"


async def test_other_days_are_not_in_the_counts(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, advance_booking_days=1)
    venue = await court(db_session)
    await make_booking(db_session, await make_student(db_session), venue, at(9, day=15))
    client = client_as(await make_student(db_session))
    sport = await db_session.get_one(Sport, venue.sport_id)

    assert slot_at(await grid(client, sport), venue, 9)["booked_count"] == 0
    tomorrow = await grid(client, sport, date="2026-12-15")
    assert tomorrow["venues"][0]["slots"][1]["booked_count"] == 1
    assert tomorrow["venues"][0]["slots"][1]["state"] == "full"


# --- GET /slots: bookings that count or not ------------------------------------------------


async def test_only_confirmed_bookings_count(db_session: AsyncSession, client_as: ClientAs) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=4)
    await make_booking(db_session, await make_student(db_session), venue, at(17))
    for status in (
        BookingStatus.CANCELLED_BY_USER,
        BookingStatus.CANCELLED_BY_ADMIN,
        BookingStatus.NO_SHOW,
    ):
        await make_booking(db_session, await make_student(db_session), venue, at(17), status=status)
    client = client_as(await make_student(db_session))

    body = await grid(client, await db_session.get_one(Sport, venue.sport_id))

    assert slot_at(body, venue, 17)["booked_count"] == 1
    assert slot_at(body, venue, 17)["spots_left"] == 3


async def test_no_show_frees_the_spot_until_the_cutoff_then_past(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=1)
    await make_booking(
        db_session, await make_student(db_session), venue, at(9), status=BookingStatus.NO_SHOW
    )
    client = client_as(await make_student(db_session))
    sport = await db_session.get_one(Sport, venue.sport_id)

    frozen_time("2026-12-14T09:30:00+05:30")
    assert slot_at(await grid(client, sport), venue, 9)["state"] == "open"
    frozen_time("2026-12-14T09:50:00+05:30")
    assert slot_at(await grid(client, sport), venue, 9)["state"] == "past"


async def test_kept_booking_counts_in_every_slot_it_overlaps(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=1)
    await make_booking(
        db_session, await make_student(db_session), venue, at(16, 30), end=at(17, 30)
    )
    client = client_as(await make_student(db_session))

    body = await grid(client, await db_session.get_one(Sport, venue.sport_id))

    for hour in (16, 17):
        slot = slot_at(body, venue, hour)
        assert (slot["booked_count"], slot["state"]) == (1, "full")
    assert slot_at(body, venue, 15)["booked_count"] == 0
    assert slot_at(body, venue, 18)["booked_count"] == 0


async def test_capacity_lowered_below_bookings_is_full_never_negative(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=4)
    for _ in range(3):
        await make_booking(db_session, await make_student(db_session), venue, at(17))
    venue.capacity = 2
    await db_session.flush()
    client = client_as(await make_student(db_session))

    body = await grid(client, await db_session.get_one(Sport, venue.sport_id))

    slot = slot_at(body, venue, 17)
    assert (slot["capacity"], slot["booked_count"], slot["spots_left"], slot["state"]) == (
        2,
        3,
        0,
        "full",
    )


async def test_capacity_raised_opens_spots_at_once(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=2)
    for _ in range(2):
        await make_booking(db_session, await make_student(db_session), venue, at(17))
    client = client_as(await make_student(db_session))
    sport = await db_session.get_one(Sport, venue.sport_id)
    assert slot_at(await grid(client, sport), venue, 17)["state"] == "full"

    venue.capacity = 4
    await db_session.flush()

    slot = slot_at(await grid(client, sport), venue, 17)
    assert (slot["spots_left"], slot["state"]) == (2, "open")


async def test_inactive_court_is_absent(db_session: AsyncSession, client_as: ClientAs) -> None:
    await make_settings(db_session)
    sport = await make_sport(db_session)
    live = await make_venue(db_session, sport)
    closed = await make_venue(db_session, sport, is_active=False)

    body = await grid(client_as(await make_student(db_session)), sport)

    assert [v["venue_id"] for v in body["venues"]] == [live.id]
    assert closed.id not in [v["venue_id"] for v in body["venues"]]


async def test_sport_slot_duration_override_changes_the_windows(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    sport = await make_sport(db_session, slot_duration_override=90)
    await make_venue(db_session, sport)

    body = await grid(client_as(await make_student(db_session)), sport)

    slots = body["venues"][0]["slots"]
    assert slots[0]["end"] == "2026-12-14T09:30:00+05:30"
    assert len(slots) == 8


# --- GET /slots: quota ---------------------------------------------------------------------


async def quota_setup(
    db_session: AsyncSession, **settings: Any
) -> tuple[Sport, Venue, Venue, User]:
    await make_settings(db_session, **settings)
    sport = await make_sport(db_session)
    first = await make_venue(db_session, sport, name="Court 1", capacity=1)
    second = await make_venue(db_session, sport, name="Court 2", capacity=1)
    return sport, first, second, await make_student(db_session)


async def test_per_sport_quota_used_limits_every_other_slot(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    sport, first, second, me = await quota_setup(db_session, quota_scope=QuotaScope.PER_SPORT)
    await make_booking(db_session, me, first, at(9))
    await make_booking(db_session, await make_student(db_session), second, at(11))

    body = await grid(client_as(me), sport)

    assert slot_at(body, first, 9)["state"] == "mine"
    assert slot_at(body, first, 10)["state"] == "limit"
    assert slot_at(body, second, 10)["state"] == "limit"
    assert slot_at(body, second, 11)["state"] == "full"  # full beats limit


async def test_per_court_scope_limits_only_that_court(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    sport, first, second, me = await quota_setup(db_session, quota_scope=QuotaScope.PER_COURT)
    await make_booking(db_session, me, first, at(9))

    body = await grid(client_as(me), sport)

    assert slot_at(body, first, 10)["state"] == "limit"
    assert slot_at(body, second, 10)["state"] == "open"


async def test_max_courts_per_day_limits_other_courts(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    sport, first, second, me = await quota_setup(
        db_session, quota_scope=QuotaScope.PER_SPORT, default_daily_quota=3, max_courts_per_day=1
    )
    await make_booking(db_session, me, first, at(9))

    body = await grid(client_as(me), sport)

    assert slot_at(body, first, 10)["state"] == "open"  # same court is still allowed
    assert slot_at(body, second, 10)["state"] == "limit"


async def test_sport_quota_override_is_used(db_session: AsyncSession, client_as: ClientAs) -> None:
    await make_settings(db_session, default_daily_quota=1)
    sport = await make_sport(db_session, daily_quota_override=2)
    venue = await make_venue(db_session, sport, capacity=1)
    me = await make_student(db_session)
    await make_booking(db_session, me, venue, at(9))

    body = await grid(client_as(me), sport)

    assert slot_at(body, venue, 10)["state"] == "open"


async def test_cancelled_bookings_do_not_count_but_no_shows_do(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    sport, first, _second, me = await quota_setup(db_session)
    await make_booking(db_session, me, first, at(9), status=BookingStatus.CANCELLED_BY_USER)
    assert slot_at(await grid(client_as(me), sport), first, 10)["state"] == "open"

    await make_booking(db_session, me, first, at(11), status=BookingStatus.NO_SHOW)

    assert slot_at(await grid(client_as(me), sport), first, 10)["state"] == "limit"


async def test_quota_of_another_sport_or_day_does_not_limit(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    sport, first, _second, me = await quota_setup(db_session, advance_booking_days=1)
    elsewhere = await court(db_session)
    await make_booking(db_session, me, elsewhere, at(9))
    await make_booking(db_session, me, first, at(9, day=15))

    assert slot_at(await grid(client_as(me), sport), first, 10)["state"] == "open"


# --- Privacy and cost ----------------------------------------------------------------------


async def test_response_never_names_other_students(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=4)
    me = await make_student(db_session)
    others = [await make_student(db_session) for _ in range(3)]
    for other in others:
        await make_booking(db_session, other, venue, at(17))
    await make_booking(db_session, me, venue, at(18))
    resp = await client_as(me).get(SLOTS, params={"sport_id": venue.sport_id})

    body = resp.json()
    assert set(body) == GRID_KEYS
    for court_out in body["venues"]:
        assert set(court_out) == VENUE_KEYS
        for slot in court_out["slots"]:
            assert set(slot) == SLOT_KEYS
    text = resp.text
    for other in others:
        for secret in (str(other.id), other.email, other.full_name):
            assert secret and secret not in text
    assert me.email not in text and str(me.id) not in text
    ids = {s["my_booking_id"] for s in body["venues"][0]["slots"] if s["my_booking_id"]}
    assert len(ids) == 1
    assert slot_at(body, venue, 17)["my_booking_id"] is None
    assert slot_at(body, venue, 17)["booked_count"] == 3


async def test_my_booking_id_is_never_another_students(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=4)
    alice = await make_student(db_session)
    bob = await make_student(db_session)
    alices = await make_booking(db_session, alice, venue, at(9))
    bobs = await make_booking(db_session, bob, venue, at(9))
    sport = await db_session.get_one(Sport, venue.sport_id)

    seen_by_alice = slot_at(await grid(client_as(alice), sport), venue, 9)
    seen_by_bob = slot_at(await grid(client_as(bob), sport), venue, 9)

    assert seen_by_alice["my_booking_id"] == str(alices.id)
    assert seen_by_bob["my_booking_id"] == str(bobs.id)
    assert seen_by_alice["booked_count"] == seen_by_bob["booked_count"] == 2


async def test_query_count_does_not_grow_with_courts_or_bookings(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    sport = await make_sport(db_session)
    first = await make_venue(db_session, sport, capacity=4)
    me = await make_student(db_session)
    statements: list[str] = []

    def count(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    assert db_session.bind is not None
    raw = db_session.bind.sync_connection  # type: ignore[union-attr]
    event.listen(raw, "before_cursor_execute", count)
    try:
        await grid(client_as(me), sport)
        small = len(statements)
        for _ in range(5):
            venue = await make_venue(db_session, sport, capacity=4)
            for hour in range(8, 20):
                for _ in range(4):
                    await make_booking(db_session, await make_student(db_session), venue, at(hour))
        await make_booking(db_session, me, first, at(9))
        statements.clear()
        await grid(client_as(me), sport)
        large = len(statements)
    finally:
        event.remove(raw, "before_cursor_execute", count)

    assert large == small
    assert large <= 8


# --- Attacks: query values, methods, IDOR via parameters -----------------------------------

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@pytest.mark.parametrize(
    "sport_id", ["", "\uff11", "1e3", "0x1", "1\x00", "1;DROP TABLE sports", "true", "1" * 5000]
)
async def test_malformed_sport_id_is_422(
    db_session: AsyncSession, client_as: ClientAs, sport_id: str
) -> None:
    await make_settings(db_session)
    client = client_as(await make_student(db_session))

    resp = await client.get(SLOTS, params={"sport_id": sport_id})

    assert resp.status_code == 422
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    assert len(sport_id) < 2 or sport_id not in resp.text  # the input is never echoed


@pytest.mark.parametrize(
    "value",
    [
        "",
        "tomorrow",
        "2026-02-30",
        "2026-12-14\x00",
        "10000-01-01",
        "२०२६-१२-१४",
        "2026-12-14T10:00:00",
        "2026-12-14' OR '1'='1",
        "9" * 5000,
    ],
)
async def test_malformed_date_is_422(
    db_session: AsyncSession, client_as: ClientAs, value: str
) -> None:
    await make_settings(db_session)
    venue = await court(db_session)
    client = client_as(await make_student(db_session))

    resp = await client.get(SLOTS, params={"sport_id": venue.sport_id, "date": value})

    assert resp.status_code == 422
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    assert len(value) < 2 or value not in resp.text  # the input is never echoed


@pytest.mark.parametrize("value", ["0001-01-01", "1970-01-01", "2026-12-13", "9999-12-31"])
async def test_dates_far_outside_the_window_are_400(
    db_session: AsyncSession, client_as: ClientAs, value: str
) -> None:
    await make_settings(db_session, advance_booking_days=30)
    venue = await court(db_session)
    client = client_as(await make_student(db_session))

    resp = await client.get(SLOTS, params={"sport_id": venue.sport_id, "date": value})

    assert resp.status_code == 400
    assert resp.json()["error_code"] == "INVALID_WINDOW"


async def test_last_day_of_the_advance_window_is_allowed_and_has_no_past_slots(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    await make_settings(db_session, advance_booking_days=30)
    venue = await court(db_session)
    client = client_as(await make_student(db_session))
    frozen_time("2026-12-14T19:59:00+05:30")

    body = await grid(client, await db_session.get_one(Sport, venue.sport_id), date="2027-01-13")

    assert body["date"] == "2027-01-13"
    assert {s["state"] for s in body["venues"][0]["slots"]} == {"open"}
    resp = await client.get(SLOTS, params={"sport_id": venue.sport_id, "date": "2027-01-14"})
    assert resp.status_code == 400


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("path", [SLOTS, SPORTS])
async def test_only_get_is_allowed(
    db_session: AsyncSession, client_as: ClientAs, method: str, path: str
) -> None:
    client = client_as(await make_student(db_session))

    resp = await client.request(method, path, params={"sport_id": 1})

    assert resp.status_code == 405
    assert resp.json()["error_code"] == "METHOD_NOT_ALLOWED"


async def test_extra_and_repeated_parameters_cannot_change_whose_view_it_is(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=4)
    alice = await make_student(db_session)
    bob = await make_student(db_session)
    bobs = await make_booking(db_session, bob, venue, at(9))
    elsewhere = await court(db_session)

    resp = await client_as(alice).get(
        f"{SLOTS}?sport_id={elsewhere.sport_id}&sport_id={venue.sport_id}"
        f"&user_id={bob.id}&caller_id={bob.id}&venue_id={venue.id}&is_mine=true",
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["sport_id"] == venue.sport_id  # the last value wins, as for any query parameter
    nine = slot_at(body, venue, 9)
    assert (nine["is_mine"], nine["my_booking_id"], nine["booked_count"]) == (False, None, 1)
    assert str(bobs.id) not in resp.text and str(bob.id) not in resp.text


# --- IST dates and day edges ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("instant", "today", "yesterday"),
    [
        # 00:00 IST is still the previous day in UTC.
        ("2026-12-14T00:00:00+05:30", "2026-12-14", "2026-12-13"),
        ("2026-12-13T18:30:00+00:00", "2026-12-14", "2026-12-13"),
        ("2026-12-14T05:29:59.999999+05:30", "2026-12-14", "2026-12-13"),
        ("2026-12-13T23:59:59.999999+05:30", "2026-12-13", "2026-12-12"),
        ("2026-12-31T23:59:59+05:30", "2026-12-31", "2026-12-30"),
        ("2026-12-31T18:30:00+00:00", "2027-01-01", "2026-12-31"),
    ],
)
async def test_today_is_the_ist_date(
    db_session: AsyncSession,
    client_as: ClientAs,
    frozen_time: FreezeTime,
    instant: str,
    today: str,
    yesterday: str,
) -> None:
    frozen_time(instant)  # before signing in: the session token is dated by this clock
    await make_settings(db_session)
    venue = await court(db_session)
    client = client_as(await make_student(db_session))

    resp = await client.get(SLOTS, params={"sport_id": venue.sport_id})

    assert resp.status_code == 200
    body = resp.json()
    assert body["date"] == today
    assert body["server_time"].endswith("+05:30")
    assert datetime.fromisoformat(body["server_time"]) == datetime.fromisoformat(instant)
    assert body["venues"][0]["slots"][0]["start"] == f"{today}T08:00:00+05:30"
    resp = await client.get(SLOTS, params={"sport_id": venue.sport_id, "date": yesterday})
    assert resp.status_code == 400


async def test_a_utc_clock_from_get_now_is_read_in_ist(
    db_session: AsyncSession, client_as: ClientAs, test_app: FastAPI
) -> None:
    await make_settings(db_session)
    venue = await court(db_session)
    test_app.dependency_overrides[get_now] = lambda: datetime(2026, 12, 14, 4, 0, tzinfo=UTC)

    body = await grid(
        client_as(await make_student(db_session)), await db_session.get_one(Sport, venue.sport_id)
    )

    assert body["server_time"] == "2026-12-14T09:30:00+05:30"
    assert slot_at(body, venue, 9)["state"] == "open"  # 30 minutes left of 09:00-10:00
    assert slot_at(body, venue, 8)["state"] == "past"


async def test_round_the_clock_hours_and_the_cutoff_to_the_microsecond(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    await make_settings(db_session, opening_time=time(0, 0), closing_time=time(23, 59))
    venue = await court(db_session)
    client = client_as(await make_student(db_session))
    sport = await db_session.get_one(Sport, venue.sport_id)

    frozen_time("2026-12-14T23:44:00+05:30")  # exactly 15 minutes before 23:59
    slots = (await grid(client, sport))["venues"][0]["slots"]
    assert (slots[0]["start"], slots[0]["end"]) == (
        "2026-12-14T00:00:00+05:30",
        "2026-12-14T01:00:00+05:30",
    )
    assert (slots[-1]["start"], slots[-1]["end"]) == (
        "2026-12-14T23:00:00+05:30",
        "2026-12-14T23:59:00+05:30",
    )
    assert len(slots) == 24
    assert slots[-1]["state"] == "open"
    assert {s["state"] for s in slots[:-1]} == {"past"}

    frozen_time("2026-12-14T23:44:00.000001+05:30")
    assert (await grid(client, sport))["venues"][0]["slots"][-1]["state"] == "past"


# --- Hours and slot lengths that do not divide evenly --------------------------------------


async def test_short_final_slot_counts_bookings_and_kept_bookings(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, opening_time=time(8, 10))
    venue = await court(db_session, capacity=2)
    # Kept from before the opening moved from 08:00 to 08:10: overlaps 18:10-19:10 and 19:10-20:00.
    await make_booking(db_session, await make_student(db_session), venue, at(19), end=at(20))
    await make_booking(db_session, await make_student(db_session), venue, at(19, 10), end=at(20))

    body = await grid(
        client_as(await make_student(db_session)), await db_session.get_one(Sport, venue.sport_id)
    )

    slots = body["venues"][0]["slots"]
    assert len(slots) == 12
    assert slots[0]["start"] == "2026-12-14T08:10:00+05:30"
    shapes = [(s["start"][11:16], s["end"][11:16], s["booked_count"], s["state"]) for s in slots]
    assert shapes[-2:] == [("18:10", "19:10", 1, "last"), ("19:10", "20:00", 2, "full")]


async def test_leftover_shorter_than_the_cutoff_is_not_offered(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, closing_time=time(20, 5), slot_duration_mins=45)
    venue = await court(db_session)

    body = await grid(
        client_as(await make_student(db_session)), await db_session.get_one(Sport, venue.sport_id)
    )

    # 08:00-20:05 is 725 minutes: 16 slots of 45 and a 5-minute leftover (< 15, dropped).
    slots = body["venues"][0]["slots"]
    assert len(slots) == 16
    assert (slots[-1]["start"], slots[-1]["end"]) == (
        "2026-12-14T19:15:00+05:30",
        "2026-12-14T20:00:00+05:30",
    )


# --- Blocks through the API ----------------------------------------------------------------


async def test_mid_slot_block_splits_the_slot_and_counts_follow_the_pieces(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, default_daily_quota=3)
    venue = await court(db_session, capacity=1)
    me = await make_student(db_session)
    await make_block(db_session, venue, at(16, 15), at(16, 45), reason="WSP")
    mine = await make_booking(db_session, me, venue, at(16, 45), end=at(17))

    body = await grid(client_as(me), await db_session.get_one(Sport, venue.sport_id))

    pieces = [
        (s["start"][11:16], s["end"][11:16], s["state"], s["booked_count"], s["block_reason"])
        for s in body["venues"][0]["slots"]
        if s["start"][11:13] == "16"
    ]
    assert pieces == [
        ("16:00", "16:15", "open", 0, None),
        ("16:15", "16:45", "blocked", 0, "WSP"),
        ("16:45", "17:00", "mine", 1, None),
    ]
    assert slot_at(body, venue, 17)["booked_count"] == 0
    assert str(mine.id) in json.dumps(body)


async def test_touching_blocks_and_absorbed_remainders_through_the_api(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    sport = await make_sport(db_session)
    venue = await make_venue(db_session, sport, name="Court 1")
    other = await make_venue(db_session, sport, name="Court 2")
    await make_block(db_session, venue, at(10), at(10, 30), reason="Practice")
    await make_block(db_session, venue, at(10, 30), at(11), reason="WSP")
    await make_block(db_session, venue, at(12), at(12, 50), reason="Match")  # 10 min left: absorbed
    await make_block(db_session, venue, at(9, day=15), at(10, day=15), reason="Tomorrow")
    await make_block(db_session, other, at(14), at(15), reason="Court 2 only")

    body = await grid(client_as(await make_student(db_session)), sport)

    by_court = {v["venue_id"]: v["slots"] for v in body["venues"]}
    first = [(s["start"][11:16], s["end"][11:16], s["block_reason"]) for s in by_court[venue.id]]
    assert ("10:00", "11:00", "Practice") in first
    assert ("12:00", "13:00", "Match") in first
    assert ("09:00", "10:00", None) in first
    assert ("14:00", "15:00", None) in first
    assert [s["state"] for s in by_court[other.id]].count("blocked") == 1


# --- Privacy: per-user state never leaks ---------------------------------------------------


async def test_every_id_in_the_body_is_one_of_the_callers_own_bookings(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, default_daily_quota=5)
    sport = await make_sport(db_session)
    shared = await make_venue(db_session, sport, name="Court 1", capacity=4)
    whole = await make_venue(db_session, sport, name="Court 2", capacity=1)
    me = await make_student(db_session)
    others = [await make_student(db_session) for _ in range(3)]
    for hour in (9, 10, 11):
        for other in others:
            await make_booking(db_session, other, shared, at(hour))
    await make_booking(db_session, others[0], whole, at(9))
    mine = {
        str((await make_booking(db_session, me, shared, at(10))).id),
        str((await make_booking(db_session, me, whole, at(12))).id),
    }
    await make_booking(db_session, me, shared, at(13), status=BookingStatus.CANCELLED_BY_USER)
    await make_booking(db_session, me, shared, at(14), status=BookingStatus.NO_SHOW)

    resp = await client_as(me).get(SLOTS, params={"sport_id": sport.id})

    assert set(UUID_RE.findall(resp.text)) == mine
    body = resp.json()
    assert slot_at(body, shared, 9)["is_mine"] is False
    assert slot_at(body, whole, 10)["state"] == "open"  # my 10:00 is on Court 1, not Court 2
    for hour in (13, 14):  # my cancelled and no-show bookings are not "mine"
        slot = slot_at(body, shared, hour)
        assert (slot["is_mine"], slot["my_booking_id"], slot["booked_count"]) == (False, None, 0)


@pytest.mark.parametrize("role", [Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY])
async def test_staff_see_counts_but_no_booking_ids(
    db_session: AsyncSession, client_as: ClientAs, role: Role
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=4)
    for _ in range(2):
        await make_booking(db_session, await make_student(db_session), venue, at(9))

    resp = await client_as(await make_staff(db_session, role=role)).get(
        SLOTS, params={"sport_id": venue.sport_id}
    )

    assert resp.status_code == 200
    assert UUID_RE.findall(resp.text) == []
    nine = slot_at(resp.json(), venue, 9)
    assert (nine["booked_count"], nine["is_mine"], nine["my_booking_id"]) == (2, False, None)


async def test_two_students_see_the_same_counts_and_only_their_own_state(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=1)
    alice = await make_student(db_session)
    bob = await make_student(db_session)
    alices = await make_booking(db_session, alice, venue, at(9))
    sport = await db_session.get_one(Sport, venue.sport_id)

    for_alice = (await grid(client_as(alice), sport))["venues"][0]["slots"]
    for_bob = (await grid(client_as(bob), sport))["venues"][0]["slots"]

    assert [s["booked_count"] for s in for_alice] == [s["booked_count"] for s in for_bob]
    assert for_alice[1]["state"] == "mine" and for_alice[1]["my_booking_id"] == str(alices.id)
    assert (for_bob[1]["state"], for_bob[1]["my_booking_id"]) == ("full", None)
    assert {s["state"] for s in for_alice if s is not for_alice[1]} == {"limit"}
    assert {s["state"] for s in for_bob if s is not for_bob[1]} == {"open"}


# --- Courts and sports that are closed -----------------------------------------------------


async def test_sport_without_an_active_court_has_an_empty_grid(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    sport = await make_sport(db_session)
    closed = await make_venue(db_session, sport, is_active=False)
    await make_block(db_session, closed, at(9), at(10))

    body = await grid(client_as(await make_student(db_session)), sport)

    assert body["venues"] == []
    assert body["sport_id"] == sport.id


async def test_a_court_under_an_inactive_sport_is_absent_from_sports_and_slots(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    closed = await make_sport(db_session, name="Closed sport", is_active=False)
    live = await make_venue(db_session, closed, name="Open court under it")
    client = client_as(await make_student(db_session))

    sports = (await client.get(SPORTS)).json()
    assert closed.id not in [s["id"] for s in sports]
    assert live.id not in [v["id"] for s in sports for v in s["venues"]]
    resp = await client.get(SLOTS, params={"sport_id": closed.id})
    assert resp.status_code == 404
    assert str(live.id) not in resp.text
