"""Adversarial checks for the staff Home, ``GET /api/v1/admin/home`` (#62).

The documented behaviour is in ``test_admin_home_api.py``; this file pins what happens at the
edges: every role and ``id_approver_roles`` combination (no card reaches a role that may not act
on it), role changes and staff removal on the next request, students in every status, odd query
strings and methods, IST midnight and the walk-in / no-show cut-offs to the microsecond, parity
with ``GET /slots`` (the numbers come from the same generator), cancelled vs no-show vs confirmed
rows, a court closed after its morning games, a capacity lowered below the booked count, unicode
names and reasons, a fixed query count on large data, ``Cache-Control`` and the app logs.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST, now_utc
from app.models import AdminBlock, Booking, User, Venue
from app.models.enums import BookingStatus, Role, VerificationStatus
from app.repositories import admin_blocks as blocks_repo
from app.repositories import bookings as bookings_repo
from app.repositories import users as users_repo
from tests.conftest import ClientAs, FreezeTime, FrozenClock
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

HOME = "/api/v1/admin/home"
NOW = "2026-12-11T15:50:00+05:30"
BOTH_APPROVERS = ["super_admin", "reception_admin"]
FORBIDDEN = {"error_code": "FORBIDDEN", "message": "You don't have access to this."}

CONFIRMED = BookingStatus.CONFIRMED
NO_SHOW = BookingStatus.NO_SHOW
CANCELLED_BY_USER = BookingStatus.CANCELLED_BY_USER
CANCELLED_BY_ADMIN = BookingStatus.CANCELLED_BY_ADMIN


def at(h: int, m: int = 0, day: int = 11, s: int = 0, us: int = 0) -> datetime:
    return datetime(2026, 12, day, h, m, s, us, tzinfo=IST)


def iso(h: int, m: int = 0, day: int = 11) -> str:
    return at(h, m, day).isoformat()


@pytest.fixture
def clock(frozen_time: FreezeTime) -> FrozenClock:
    return frozen_time(NOW)


@pytest.fixture
async def staff(db_session: AsyncSession, clock: FrozenClock) -> dict[Role, User]:
    await make_settings(db_session)
    return {
        role: await make_staff(db_session, role=role)
        for role in (Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY)
    }


def ok(resp: httpx.Response) -> dict[str, Any]:
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    body: dict[str, Any] = resp.json()
    return body


async def home(client_as: ClientAs, user: User, params: Any = None) -> dict[str, Any]:
    return ok(await client_as(user).get(HOME, params=params))


async def small_world(session: AsyncSession) -> None:
    """A waiting student, a court with a game at 16:00 and a block tomorrow."""
    await make_student(session, status=VerificationStatus.PENDING, id_card_uploaded_at=at(9))
    court = await make_venue(session, await make_sport(session, name="Badminton"), name="Court 1")
    await make_booking(session, await make_student(session), court, at(16))
    await make_block(session, court, at(9, day=12), at(10, day=12), reason="WSP")


# --- Role trimming ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "approvers", "sees_ids", "sees_blocks"),
    [
        (Role.SUPER_ADMIN, BOTH_APPROVERS, True, True),
        (Role.RECEPTION_ADMIN, BOTH_APPROVERS, True, True),
        (Role.VIEW_ONLY, BOTH_APPROVERS, False, False),
        (Role.SUPER_ADMIN, ["super_admin"], True, True),
        (Role.RECEPTION_ADMIN, ["super_admin"], False, True),
        (Role.VIEW_ONLY, ["super_admin"], False, False),
    ],
)
async def test_each_role_gets_only_the_cards_it_can_act_on(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: dict[Role, User],
    role: Role,
    approvers: list[str],
    sees_ids: bool,
    sees_blocks: bool,
) -> None:
    await small_world(db_session)
    await make_settings(db_session, id_approver_roles=approvers)
    full = await home(client_as, staff[Role.SUPER_ADMIN])
    assert full["ids_waiting"]["count"] == 1
    assert full["upcoming_blocks"]["count_next_7_days"] == 1

    body = await home(client_as, staff[role])

    assert body == full | {
        "ids_waiting": full["ids_waiting"] if sees_ids else None,
        "upcoming_blocks": full["upcoming_blocks"] if sees_blocks else None,
    }


async def test_role_changes_apply_on_the_next_request_with_the_same_cookie(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    await small_world(db_session)
    member = staff[Role.VIEW_ONLY]
    client = client_as(member)

    def cards(body: dict[str, Any]) -> tuple[bool, bool]:
        return body["ids_waiting"] is not None, body["upcoming_blocks"] is not None

    assert cards(ok(await client.get(HOME))) == (False, False)
    member.role = Role.RECEPTION_ADMIN
    await db_session.flush()
    assert cards(ok(await client.get(HOME))) == (True, True)
    member.role = Role.VIEW_ONLY
    await db_session.flush()
    assert cards(ok(await client.get(HOME))) == (False, False)


async def test_removed_staff_are_refused_on_the_next_request(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    """Removing a staff member makes them a ``PENDING`` student (#68): no Home at all."""
    member = staff[Role.RECEPTION_ADMIN]
    client = client_as(member)
    ok(await client.get(HOME))
    member.role = Role.STUDENT
    member.verification_status = VerificationStatus.PENDING
    await db_session.flush()

    resp = await client.get(HOME)

    assert (resp.status_code, resp.json()) == (403, FORBIDDEN)


@pytest.mark.parametrize(
    ("status", "with_id_card"),
    [
        (VerificationStatus.PENDING, False),
        (VerificationStatus.PENDING, True),
        (VerificationStatus.APPROVED, True),
        (VerificationStatus.EXPIRED, True),
        (VerificationStatus.REVOKED, True),
    ],
)
async def test_students_in_every_status_get_403_without_any_number(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: dict[Role, User],
    status: VerificationStatus,
    with_id_card: bool,
) -> None:
    await small_world(db_session)
    student = await make_student(db_session, status=status, with_id_card=with_id_card)

    for params in (None, {"role": "super_admin"}, {"date": "2026-12-11"}):
        resp = await client_as(student).get(HOME, params=params)
        assert (resp.status_code, resp.json()) == (403, FORBIDDEN)


async def test_a_forged_or_missing_session_is_401_and_not_cached(
    db_session: AsyncSession,
    client_as: ClientAs,
    client: httpx.AsyncClient,
    staff: dict[Role, User],
) -> None:
    forged = client_as(staff[Role.SUPER_ADMIN])
    token = forged.cookies.get("au_session")
    assert token is not None
    forged.cookies.set("au_session", token[:-2] + "xx", domain="testserver.local")

    for resp in (await forged.get(HOME), await client.get(HOME)):
        assert resp.status_code == 401
        assert resp.json()["error_code"] == "UNAUTHENTICATED"
        assert resp.headers["cache-control"] == "no-store"
        assert "ids_waiting" not in resp.text


async def test_query_parameters_cannot_change_the_role_the_day_or_the_clock(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    await small_world(db_session)
    hostile = {
        "date": "2020-01-01",
        "now": "2026-12-12T08:00:00+05:30",
        "server_time": "2026-12-12T08:00:00+05:30",
        "role": "super_admin",
        "permissions": "review_ids",
        "ids_waiting": "1",
        "expiry_reminder_days": "100000",
        "x": "\x00' OR 1=1 --",
    }

    for role in staff:
        plain = await home(client_as, staff[role])
        assert await home(client_as, staff[role], hostile) == plain
    viewer = await home(client_as, staff[Role.VIEW_ONLY], hostile)
    assert (viewer["ids_waiting"], viewer["upcoming_blocks"]) == (None, None)
    assert viewer["date"] == "2026-12-11"


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_no_write_method_on_home(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User], method: str
) -> None:
    await small_world(db_session)

    resp = await client_as(staff[Role.SUPER_ADMIN]).request(method, HOME, json={"date": "x"})

    assert resp.status_code == 405, resp.text
    assert await db_session.scalar(select(func.count()).select_from(Booking)) == 1
    assert await db_session.scalar(select(func.count()).select_from(AdminBlock)) == 1


# --- Time edges ------------------------------------------------------------------------------


async def test_ist_midnight_to_the_microsecond(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User], clock: FrozenClock
) -> None:
    """Every "today" number switches at 00:00:00 IST, not a microsecond earlier."""
    court = await make_venue(db_session, await make_sport(db_session), capacity=4)
    for _ in range(2):
        await make_booking(db_session, await make_student(db_session), court, at(10, day=11))
    for _ in range(3):
        await make_booking(db_session, await make_student(db_session), court, at(8, day=12))
    await make_booking(db_session, await make_student(db_session), court, at(10, day=4))
    for _ in range(2):
        await make_booking(db_session, await make_student(db_session), court, at(10, day=5))
    await make_block(db_session, court, at(9, day=12), at(10, day=12), reason="WSP")
    for last_day in (date(2026, 12, 11), date(2027, 1, 10), date(2027, 1, 11), date(2027, 1, 11)):
        await make_student(db_session, verified_until=last_day)
    viewer = staff[Role.SUPER_ADMIN]

    clock.move_to(at(23, 59, day=11, s=59, us=999_999))
    late = await home(client_as, viewer)
    clock.move_to(at(0, 0, day=12))
    early = await home(client_as, viewer)

    assert late["date"] == "2026-12-11"
    assert late["starting_soon"] is None
    assert late["today"] == {
        "bookings_today": 2,
        "bookings_same_weekday_last_week": 1,
        "players_on_court_now": 0,
        "courts_in_use_now": 0,
        "courts_active": 1,
        "no_shows_today": 0,
        "cancellations_today": 0,
        "spots_offered_today": 12 * 4,
        "spots_free_today": 0,
        # 11 Dec (its last valid day) and 10 Jan; 11 Jan is 31 days away.
        "access_ending_soon": 2,
    }
    assert [i["block_date"] for i in late["upcoming_blocks"]["items"]] == ["2026-12-12"]

    assert (early["date"], early["server_time"]) == ("2026-12-12", "2026-12-12T00:00:00+05:30")
    assert early["starting_soon"]["start"] == iso(8, day=12)
    assert [(s["booked_count"], s["spots_left"]) for s in early["starting_soon"]["slots"]] == [
        (3, 1)
    ]
    assert early["today"] == {
        "bookings_today": 3,
        "bookings_same_weekday_last_week": 2,
        "players_on_court_now": 0,
        "courts_in_use_now": 0,
        "courts_active": 1,
        "no_shows_today": 0,
        "cancellations_today": 0,
        "spots_offered_today": 11 * 4,
        "spots_free_today": 11 * 4 - 3,
        # 11 Dec has passed (EXPIRED from today); 10 Jan and both 11 Jan count.
        "access_ending_soon": 3,
    }
    assert [i["block_date"] for i in early["upcoming_blocks"]["items"]] == ["2026-12-12"]


@pytest.mark.parametrize(
    ("moment", "free_in_the_running_slot"),
    [
        (at(15, 44, s=59, us=999_999), 3),
        (at(15, 45), 3),  # exactly walk_in_cutoff_mins (15) left: still bookable
        (at(15, 45, us=1), 0),
    ],
)
async def test_spots_free_follow_the_walk_in_cutoff_to_the_microsecond(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: dict[Role, User],
    clock: FrozenClock,
    moment: datetime,
    free_in_the_running_slot: int,
) -> None:
    court = await make_venue(db_session, await make_sport(db_session), capacity=4)
    await make_booking(db_session, await make_student(db_session), court, at(15))
    clock.move_to(moment)

    today = (await home(client_as, staff[Role.VIEW_ONLY]))["today"]

    # 16:00-20:00 are untouched: 4 slots x 4 spots.
    assert today["spots_free_today"] == 16 + free_in_the_running_slot
    assert today["players_on_court_now"] == 1


async def test_the_no_show_cut_off_never_turns_a_game_into_a_no_show_by_itself(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User], clock: FrozenClock
) -> None:
    """Only staff mark no-shows (from ``start + no_show_after_mins``); the clock alone changes
    no count, and a marked no-show frees its spot at once while enough of the slot is left."""
    await make_settings(db_session, no_show_after_mins=10)
    court = await make_venue(db_session, await make_sport(db_session), capacity=4)
    bookings = [
        await make_booking(db_session, await make_student(db_session), court, at(16))
        for _ in range(2)
    ]
    viewer = staff[Role.VIEW_ONLY]

    seen = []
    for moment in (at(16, 9, s=59, us=999_999), at(16, 10), at(16, 10, us=1)):
        clock.move_to(moment)
        today = (await home(client_as, viewer))["today"]
        seen.append((today["players_on_court_now"], today["no_shows_today"]))
    assert seen == [(2, 0)] * 3

    bookings[0].status = NO_SHOW
    bookings[0].no_show_at = now_utc()
    await db_session.flush()
    today = (await home(client_as, viewer))["today"]
    assert (today["players_on_court_now"], today["no_shows_today"]) == (1, 1)
    assert today["bookings_today"] == 2
    # 16:00-17:00 has 50 minutes left: 4 - 1 free, plus 17:00-20:00 untouched.
    assert today["spots_free_today"] == 3 + 3 * 4


# --- Parity with GET /slots ------------------------------------------------------------------


async def expected_from_slots(client: httpx.AsyncClient, now: datetime) -> dict[str, Any]:
    """What Home must say, recomputed from ``GET /sports`` and ``GET /slots`` alone."""
    sports = (await client.get("/api/v1/sports")).json()
    offered = 0
    free = 0
    upcoming: list[tuple[datetime, dict[str, Any]]] = []
    for sport in sports:
        grid = ok(await client.get("/api/v1/slots", params={"sport_id": sport["id"]}))
        for venue in grid["venues"]:
            for slot in venue["slots"]:
                if slot["state"] == "blocked":
                    continue
                offered += slot["capacity"]
                if slot["state"] != "past":
                    free += slot["spots_left"]
                start = datetime.fromisoformat(slot["start"])
                if start > now:
                    upcoming.append(
                        (
                            start,
                            {
                                "venue_id": venue["venue_id"],
                                "venue_name": venue["name"],
                                "sport_id": sport["id"],
                                "sport_name": sport["name"],
                                "end": slot["end"],
                                "capacity": slot["capacity"],
                                "booked_count": slot["booked_count"],
                                "spots_left": slot["spots_left"],
                            },
                        )
                    )
    soon: dict[str, Any] | None = None
    if upcoming:
        first = min(start for start, _ in upcoming)
        slots = [slot for start, slot in upcoming if start == first]
        soon = {
            "start": first.isoformat(),
            "games": sum(1 for s in slots if s["booked_count"] > 0),
            "players": sum(s["booked_count"] for s in slots),
            "spots_free": sum(s["spots_left"] for s in slots),
            "slots": slots,
        }
    courts = sum(len(sport["venues"]) for sport in sports)
    return {"offered": offered, "free": free, "starting_soon": soon, "courts_active": courts}


@pytest.mark.parametrize(
    "moment",
    [
        at(7),
        at(8, 10),
        at(11, 55),
        at(15, 54, s=59),
        at(15, 55),
        at(15, 55, us=1),
        at(16, 20),
        at(18, 39, s=59, us=999_999),
        at(19, 30),
        at(20),
        at(23, 59, s=59, us=999_999),
    ],
    ids=str,
)
async def test_numbers_match_get_slots_at_every_moment(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: dict[Role, User],
    clock: FrozenClock,
    moment: datetime,
) -> None:
    """Opening 08:10: hourly slots end with a short 19:10-20:00 slot; the 90-minute sport ends
    with 18:40-20:00. A mid-slot block, a whole court, a no-show, cancellations, a closed court
    and a closed sport are all in play."""
    await make_settings(db_session, opening_time=time(8, 10))
    badminton = await make_sport(db_session, name="Badminton")
    squash = await make_sport(db_session, name="Squash", slot_duration_override=90)
    closed_sport = await make_sport(db_session, name="Hockey", is_active=False)
    court_1 = await make_venue(db_session, badminton, name="Court 1", capacity=4)
    whole = await make_venue(db_session, badminton, name="Court 2", capacity=1)
    await make_venue(db_session, badminton, name="Court 3", is_active=False)
    squash_1 = await make_venue(db_session, squash, name="Squash 1", capacity=2)
    ground = await make_venue(db_session, closed_sport, name="Ground", capacity=1)
    await make_block(db_session, court_1, at(12, 25), at(12, 55), reason="Repairs")
    await make_block(db_session, squash_1, at(15, 40), at(17, 10), reason="Coaching")
    await make_block(db_session, ground, at(16, 10), at(17, 10), reason="Closed anyway")
    players = [await make_student(db_session) for _ in range(8)]
    for player in players[:3]:
        await make_booking(db_session, player, court_1, at(15, 10))
    await make_booking(db_session, players[3], court_1, at(15, 10), status=NO_SHOW)
    await make_booking(db_session, players[4], court_1, at(16, 10))
    await make_booking(db_session, players[5], court_1, at(16, 10), status=CANCELLED_BY_USER)
    await make_booking(db_session, players[6], whole, at(16, 10))
    await make_booking(db_session, players[7], whole, at(19, 10), end=at(20))
    await make_booking(db_session, players[0], squash_1, at(18, 40), end=at(20))
    await make_booking(db_session, players[1], court_1, at(12, 10), end=at(12, 25))
    viewer = staff[Role.VIEW_ONLY]
    clock.move_to(moment)

    body = await home(client_as, viewer)
    expected = await expected_from_slots(client_as(viewer), moment)

    assert body["starting_soon"] == expected["starting_soon"]
    assert body["today"]["spots_offered_today"] == expected["offered"]
    assert body["today"]["spots_free_today"] == expected["free"]
    assert body["today"]["courts_active"] == expected["courts_active"] == 3


@pytest.mark.parametrize("reminder_days", [1, 30, 182, 365])
async def test_access_ending_soon_matches_the_id_checks_expiring_filter(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User], reminder_days: int
) -> None:
    """The Home tile and ID checks' "Expiring soon" filter (``status=APPROVED`` with
    ``expiring_within_days``) count the same students, by ``verified_until`` as #185 defines it
    (valid through that day; approval sets it ``verification_validity_months`` ahead)."""
    today = date(2026, 12, 11)
    for offset in (-1, 0, 1, 29, 30, 31, 181, 182, 183, 365, 366):
        await make_student(db_session, verified_until=today + timedelta(days=offset))
    for status in (VerificationStatus.EXPIRED, VerificationStatus.REVOKED):
        await make_student(db_session, status=status, verified_until=today + timedelta(days=3))
    await make_student(db_session, status=VerificationStatus.PENDING)
    await make_settings(
        db_session, expiry_reminder_days=reminder_days, verification_validity_months=6
    )
    admin = staff[Role.SUPER_ADMIN]

    tile = (await home(client_as, admin))["today"]["access_ending_soon"]
    listed = ok(
        await client_as(admin).get(
            "/api/v1/admin/users",
            params={"status": "APPROVED", "expiring_within_days": reminder_days},
        )
    )["total"]

    assert tile == listed
    assert tile == {1: 2, 30: 4, 182: 7, 365: 9}[reminder_days]


async def test_ids_waiting_matches_the_id_checks_queue_header(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    """The Home badge and the ID checks header never disagree, whatever students are around:
    waiting, still onboarding, photos deleted, re-uploaded after expiry, staff removed."""
    await make_student(db_session, status=VerificationStatus.PENDING, id_card_uploaded_at=at(11))
    await make_student(db_session, status=VerificationStatus.PENDING, id_card_uploaded_at=at(8, 5))
    await make_student(db_session, status=VerificationStatus.PENDING, with_id_card=False)
    await make_student(
        db_session,
        status=VerificationStatus.PENDING,
        id_card_front_path=None,
        id_card_back_path=None,
    )
    # Removed staff: back to a PENDING student without photos (#68), not waiting.
    await make_student(db_session, status=VerificationStatus.PENDING, with_id_card=False)
    await make_student(db_session, status=VerificationStatus.EXPIRED)
    admin = staff[Role.RECEPTION_ADMIN]

    card = (await home(client_as, admin))["ids_waiting"]
    header = ok(await client_as(admin).get("/api/v1/admin/users"))

    assert card == {"count": 2, "oldest_waiting_since": iso(8, 5)}
    assert (header["waiting_count"], header["oldest_waiting_since"]) == (
        card["count"],
        card["oldest_waiting_since"],
    )


# --- Rows that must not count, or not twice ---------------------------------------------------


async def test_only_confirmed_rows_take_a_spot_in_the_next_slot(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    court = await make_venue(db_session, await make_sport(db_session), capacity=4)
    for status in (CONFIRMED, CONFIRMED, CANCELLED_BY_USER, CANCELLED_BY_ADMIN):
        await make_booking(db_session, await make_student(db_session), court, at(16), status=status)
    # A game that ends exactly when the next slot starts does not take a spot in it.
    await make_booking(db_session, await make_student(db_session), court, at(15))

    body = await home(client_as, staff[Role.VIEW_ONLY])

    soon = body["starting_soon"]
    assert [(s["booked_count"], s["spots_left"]) for s in soon["slots"]] == [(2, 2)]
    assert (soon["games"], soon["players"], soon["spots_free"]) == (1, 2, 2)
    assert (body["today"]["bookings_today"], body["today"]["cancellations_today"]) == (3, 2)


async def test_a_capacity_lowered_below_the_booked_count_never_gives_negative_spots(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    court = await make_venue(db_session, await make_sport(db_session), capacity=4)
    for _ in range(4):
        await make_booking(db_session, await make_student(db_session), court, at(16))
    court.capacity = 2
    await db_session.flush()

    body = await home(client_as, staff[Role.VIEW_ONLY])

    soon = body["starting_soon"]
    assert [(s["capacity"], s["booked_count"], s["spots_left"]) for s in soon["slots"]] == [
        (2, 4, 0)
    ]
    assert soon["spots_free"] == 0
    # 16:00 is full; 17:00-20:00 give 3 x 2.
    assert body["today"]["spots_free_today"] == 6
    assert body["today"]["spots_offered_today"] == 12 * 2


async def test_a_court_closed_after_its_morning_games_keeps_them_in_the_day_count_only(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    """Closing a court cancels its future games (booking-engine.md §3); the games already
    played still happened today, but the court offers nothing any more."""
    sport = await make_sport(db_session)
    open_court = await make_venue(db_session, sport, capacity=1)
    closed = await make_venue(db_session, sport, capacity=4)
    for hour in (9, 10):
        await make_booking(db_session, await make_student(db_session), closed, at(hour))
    await make_booking(
        db_session, await make_student(db_session), closed, at(17), status=CANCELLED_BY_ADMIN
    )
    closed.is_active = False
    await db_session.flush()

    body = await home(client_as, staff[Role.VIEW_ONLY])

    assert [s["venue_id"] for s in body["starting_soon"]["slots"]] == [open_court.id]
    assert (
        body["today"]["bookings_today"],
        body["today"]["cancellations_today"],
        body["today"]["courts_active"],
        body["today"]["spots_offered_today"],
        body["today"]["spots_free_today"],
    ) == (2, 1, 1, 12, 4)


# --- Unicode and odd text --------------------------------------------------------------------


async def test_unicode_names_and_reasons_come_back_verbatim_and_group_exactly(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    sport = await make_sport(db_session, name="बैडमिंटन")
    courts = [await make_venue(db_session, sport, name=f"कोर्ट {n} 🏸") for n in (1, 2, 3)]
    reason = "Inter-college practice — शनिवार 🏆 <b>&amp;</b> " + "x" * 400
    for court in courts[:2]:
        await make_block(db_session, court, at(10, day=12), at(11, day=12), reason=reason)
    # The same text plus a trailing space is a different reason: its own item.
    await make_block(db_session, courts[2], at(10, day=12), at(11, day=12), reason=reason + " ")

    items = (await home(client_as, staff[Role.SUPER_ADMIN]))["upcoming_blocks"]["items"]

    assert [(item["reason"], item["venue_names"]) for item in items] == [
        (reason, ["बैडमिंटन · कोर्ट 1 🏸", "बैडमिंटन · कोर्ट 2 🏸"]),
        (reason + " ", ["बैडमिंटन · कोर्ट 3 🏸"]),
    ]


async def test_blocks_on_closed_courts_and_sports_are_still_listed(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    closed_sport = await make_sport(db_session, name="Hockey", is_active=False)
    ground = await make_venue(db_session, closed_sport, name="Ground")
    await make_block(db_session, ground, at(10, day=12), at(11, day=12), reason="Re-turfing")

    body = await home(client_as, staff[Role.RECEPTION_ADMIN])

    assert [i["venue_names"] for i in body["upcoming_blocks"]["items"]] == [["Hockey · Ground"]]
    assert body["today"]["courts_active"] == 0
    assert body["starting_soon"] is None


# --- Repository guards -----------------------------------------------------------------------


async def test_repositories_refuse_naive_times_and_empty_windows(
    db_session: AsyncSession, clock: FrozenClock
) -> None:
    naive = at(15, 50).replace(tzinfo=None)
    with pytest.raises(ValueError, match="timezone-aware"):
        await bookings_repo.home_booking_counts(
            db_session, today=date(2026, 12, 11), last_week=date(2026, 12, 4), now=naive
        )
    with pytest.raises(ValueError):
        await blocks_repo.list_upcoming_with_courts(
            db_session, now=naive, horizon=naive + timedelta(days=7)
        )
    await make_student(db_session, verified_until=date(2026, 12, 20))
    assert (
        await users_repo.count_access_ending(
            db_session, first_day=date(2026, 12, 21), last_day=date(2026, 12, 20)
        )
        == 0
    )


# --- Cost and logs ---------------------------------------------------------------------------


@contextmanager
def statements(db: AsyncSession) -> Iterator[list[str]]:
    sync_engine = db.bind.engine.sync_engine  # type: ignore[union-attr]
    seen: list[str] = []

    def record(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        seen.append(statement)

    event.listen(sync_engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(sync_engine, "before_cursor_execute", record)


async def big_world(session: AsyncSession, scale: int) -> None:
    """``scale`` sports (one with 90-minute slots), each with ``scale`` courts, games all day,
    blocks today and in the next week, waiting students and students whose access ends soon."""
    admin = await make_staff(session, role=Role.SUPER_ADMIN)
    for n in range(scale):
        sport = await make_sport(session, slot_duration_override=90 if n == 0 else None)
        for c in range(scale):
            court: Venue = await make_venue(session, sport, capacity=4)
            await make_block(session, court, at(12), at(13), created_by=admin)
            for day in range(12, 12 + min(scale, 6)):
                await make_block(session, court, at(9, day=day), at(10, day=day), created_by=admin)
            # The 90-minute sport's slots start 08:00, 09:30, ... 15:30, 17:00, 18:30.
            starts = (
                ((at(8), at(9, 30)), (at(17), at(18, 30)))
                if n == 0
                else (
                    (at(8), at(9)),
                    (at(15), at(16)),
                    (at(18), at(19)),
                )
            )
            for start, end in starts:
                for status in (CONFIRMED, NO_SHOW, CANCELLED_BY_USER):
                    student = await make_student(session)
                    await make_booking(session, student, court, start, end=end, status=status)
            await make_booking(session, await make_student(session), court, at(10, day=4))
            if c == 0:
                await make_student(
                    session, status=VerificationStatus.PENDING, id_card_uploaded_at=at(9)
                )
                await make_student(session, verified_until=date(2026, 12, 20))


async def test_a_fixed_number_of_queries_per_role_whatever_the_data(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    async def count(role: Role) -> tuple[int, dict[str, Any]]:
        with statements(db_session) as seen:
            body = await home(client_as, staff[role])
        return len(seen), body

    await big_world(db_session, 1)
    small = {role: (await count(role))[0] for role in staff}
    await big_world(db_session, 6)
    large = {}
    for role in staff:
        large[role], body = await count(role)

    assert large == small
    assert large[Role.SUPER_ADMIN] == large[Role.RECEPTION_ADMIN]
    # View only skips the ID queue and the upcoming blocks.
    assert large[Role.VIEW_ONLY] == large[Role.SUPER_ADMIN] - 2
    assert large[Role.SUPER_ADMIN] <= 12
    assert body["today"]["courts_active"] == 1 + 36
    assert len(body["starting_soon"]["slots"]) > 0


async def test_no_name_email_or_reason_reaches_the_app_logs(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: dict[Role, User],
    caplog: pytest.LogCaptureFixture,
) -> None:
    court = await make_venue(db_session, await make_sport(db_session))
    riya = await make_student(
        db_session,
        full_name="Riya Shah",
        email="riya.shah@ahduni.edu.in",
        status=VerificationStatus.PENDING,
        id_card_uploaded_at=at(9),
    )
    sam = await make_student(db_session, full_name="Sam Iyer", email="sam.iyer@ahduni.edu.in")
    await make_booking(db_session, sam, court, at(16))
    await make_booking(
        db_session, sam, court, at(10), status=CANCELLED_BY_ADMIN, cancellation_reason="Sam hurt"
    )
    await make_block(db_session, court, at(18), at(19), reason="Private note for Riya")

    with caplog.at_level(logging.DEBUG):
        for role in staff:
            body = await home(client_as, staff[role])
            for value in (
                riya.email,
                sam.email,
                "Riya Shah",
                "Sam Iyer",
                str(riya.id),
                str(sam.id),
            ):
                assert value not in str(body)

    logged = " ".join(
        f"{record.getMessage()} {record.__dict__}"
        for record in caplog.records
        if record.name.startswith("app")
    )
    for value in ("Riya", "riya.shah", "Sam", "sam.iyer", "Private note", str(riya.id)):
        assert value not in logged


async def test_a_fresh_install_without_courts_or_rows_is_all_zeros_for_every_role(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    bodies = {role: await home(client_as, staff[role]) for role in staff}

    for role, body in bodies.items():
        assert body["starting_soon"] is None
        assert set(body["today"].values()) == {0}
        if role is Role.VIEW_ONLY:
            assert (body["ids_waiting"], body["upcoming_blocks"]) == (None, None)
