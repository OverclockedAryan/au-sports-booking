"""``GET /api/v1/admin/bookings/today`` (#63) against PostgreSQL with a frozen clock.

Clock: Monday 2026-12-14 16:20 IST, inside the 16:00-17:00 slot. Default settings: 08:00-20:00,
60-minute slots, walk-in cutoff 15, ``no_show_after_mins`` 10. The role x endpoint matrix itself
is in tests/authz; the roster the board reuses is in tests/integration/test_admin_roster_api.py.
"""

import json
import logging
from collections.abc import Iterator
from datetime import datetime, time
from typing import Any

import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST
from app.models import Sport, User, Venue
from app.models.enums import BookingStatus, Role
from tests.conftest import ClientAs, FreezeTime
from tests.factories import (
    make_block,
    make_booking,
    make_program,
    make_settings,
    make_sport,
    make_staff,
    make_student,
    make_venue,
)

pytestmark = pytest.mark.db

NOW = "2026-12-14T16:20:00+05:30"
TODAY = "/api/v1/admin/bookings/today"
ROSTER = "/api/v1/admin/bookings/roster"
SPORT_404 = {"error_code": "NOT_FOUND", "message": "We couldn't find that sport."}
VENUE_KEYS = ["venue_id", "venue_name", "sport_id", "sport_name", "capacity", "is_active", "slots"]
SLOT_KEYS = [
    "start",
    "end",
    "capacity",
    "booked_count",
    "spots_left",
    "no_show_count",
    "block_reason",
    "no_show_allowed_from",
    "is_now",
    "is_past",
    "players",
]
# A board slot is the roster slot without these: its court and the response carry them once.
ROSTER_ONLY_KEYS = {"venue_id", "venue_name", "sport_id", "sport_name", "server_time"}
# A board player is the roster's player, every field (#63; #87 reads the roster panel from it).
PLAYER_KEYS = [
    "booking_id",
    "user_id",
    "full_name",
    "initials",
    "email",
    "program",
    "admission_year",
    "spot_no",
    "status",
    "no_show_at",
    "no_show_by_name",
    "created_at",
]
HOURS = [f"2026-12-14T{h:02d}:00:00+05:30" for h in range(8, 20)]


def at(h: int, m: int = 0, day: int = 14) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=IST)


@pytest.fixture(autouse=True)
def _clock(frozen_time: FreezeTime) -> None:
    frozen_time(NOW)


@pytest.fixture
async def staff(db_session: AsyncSession) -> User:
    await make_settings(db_session)
    return await make_staff(db_session, role=Role.VIEW_ONLY)


@pytest.fixture
def statements(db_session: AsyncSession) -> Iterator[list[str]]:
    """Every SQL statement sent on the test's connection (the app shares ``db_session``)."""
    sent: list[str] = []

    def count(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        sent.append(statement)

    assert db_session.bind is not None
    raw = db_session.bind.sync_connection  # type: ignore[union-attr]
    event.listen(raw, "before_cursor_execute", count)
    try:
        yield sent
    finally:
        event.remove(raw, "before_cursor_execute", count)


async def board(client: httpx.AsyncClient, **params: str | int) -> dict[str, Any]:
    resp = await client.get(TODAY, params=params)
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


def venue_of(body: dict[str, Any], venue: Venue) -> dict[str, Any]:
    [entry] = [v for v in body["venues"] if v["venue_id"] == venue.id]
    return dict(entry)


def slot_at(entry: dict[str, Any], start: datetime) -> dict[str, Any]:
    [slot] = [s for s in entry["slots"] if s["start"] == start.isoformat()]
    return dict(slot)


async def court(
    session: AsyncSession, capacity: int = 4, sport: Sport | None = None, **fields: Any
) -> Venue:
    return await make_venue(
        session, sport or await make_sport(session), capacity=capacity, **fields
    )


# --- The documented shape ------------------------------------------------------------------


async def test_one_court_with_players_no_show_and_cancelled_bookings(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    badminton = await make_sport(db_session, name="Badminton")
    venue = await make_venue(db_session, badminton, name="Court 1", capacity=4)
    btech = await make_program(db_session, name="B.Tech")
    aarav = await make_student(
        db_session,
        full_name="Aarav Patel",
        email="aarav.p@ahduni.edu.in",
        program=btech,
        admission_year=2024,
    )
    b1 = await make_booking(db_session, aarav, venue, at(16), spot_no=1, created_at=at(9, 12))
    b2 = await make_booking(db_session, await make_student(db_session), venue, at(16), spot_no=2)
    absent = await make_booking(
        db_session,
        await make_student(db_session),
        venue,
        at(16),
        status=BookingStatus.NO_SHOW,
        spot_no=3,
        no_show_at=at(16, 12),
    )
    cancelled = await make_student(db_session)
    await make_booking(db_session, cancelled, venue, at(16), status=BookingStatus.CANCELLED_BY_USER)

    resp = await client_as(staff).get(TODAY)

    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert list(body) == ["date", "server_time", "now_slot_start", "venues"]
    assert (body["date"], body["server_time"], body["now_slot_start"]) == (
        "2026-12-14",
        NOW,
        "2026-12-14T16:00:00+05:30",
    )
    [entry] = body["venues"]
    assert list(entry) == VENUE_KEYS
    assert {k: v for k, v in entry.items() if k != "slots"} == {
        "venue_id": venue.id,
        "venue_name": "Court 1",
        "sport_id": badminton.id,
        "sport_name": "Badminton",
        "capacity": 4,
        "is_active": True,
    }
    assert [s["start"] for s in entry["slots"]] == HOURS
    assert all(list(s) == SLOT_KEYS for s in entry["slots"])
    slot = slot_at(entry, at(16))
    players = slot.pop("players")
    assert slot == {
        "start": "2026-12-14T16:00:00+05:30",
        "end": "2026-12-14T17:00:00+05:30",
        "capacity": 4,
        "booked_count": 2,
        "spots_left": 2,
        "no_show_count": 1,
        "block_reason": None,
        "no_show_allowed_from": "2026-12-14T16:10:00+05:30",
        "is_now": True,
        "is_past": False,
    }
    assert [p["booking_id"] for p in players] == [str(b1.id), str(b2.id), str(absent.id)]
    assert all(list(p) == PLAYER_KEYS for p in players)
    assert players[0] == {
        "booking_id": str(b1.id),
        "user_id": str(aarav.id),
        "full_name": "Aarav Patel",
        "initials": "AP",
        "email": "aarav.p@ahduni.edu.in",
        "program": {"id": btech.id, "name": "B.Tech"},
        "admission_year": 2024,
        "spot_no": 1,
        "status": "CONFIRMED",
        "no_show_at": None,
        "no_show_by_name": None,
        "created_at": "2026-12-14T09:12:00+05:30",
    }
    assert players[2]["status"] == "NO_SHOW"
    assert players[2]["no_show_at"] == "2026-12-14T16:12:00+05:30"
    assert str(cancelled.id) not in resp.text
    other_slots = [s for s in entry["slots"] if s["start"] != slot["start"]]
    assert all(s["players"] == [] and s["booked_count"] == 0 for s in other_slots)


async def test_no_courts_gives_an_empty_board(client_as: ClientAs, staff: User) -> None:
    body = await board(client_as(staff))

    assert body == {"date": "2026-12-14", "server_time": NOW, "now_slot_start": None, "venues": []}


# --- Acceptance: the board equals the roster -----------------------------------------------


async def test_every_slot_equals_the_roster_for_the_same_court_and_start(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    badminton = await make_sport(db_session, name="Badminton")
    squash = await make_sport(db_session, name="Squash", slot_duration_override=90)
    c1 = await make_venue(db_session, badminton, name="Court 1", capacity=4)
    c2 = await make_venue(db_session, badminton, name="Court 2", capacity=2)
    s1 = await make_venue(db_session, squash, name="Court A", capacity=1)
    marker = await make_staff(db_session, role=Role.RECEPTION_ADMIN, full_name="Ravi Kumar")
    await make_block(db_session, c1, at(18), at(19), reason="Practice")
    await make_block(db_session, c2, at(17, 15), at(17, 45), reason="WSP")
    for hour in (9, 12, 16):
        await make_booking(db_session, await make_student(db_session), c1, at(hour))
        await make_booking(db_session, await make_student(db_session), c1, at(hour))
        await make_booking(db_session, await make_student(db_session), c2, at(hour))
    await make_booking(
        db_session,
        await make_student(db_session),
        c1,
        at(16),
        status=BookingStatus.NO_SHOW,
        no_show_by=marker.id,
    )
    await make_booking(
        db_session,
        await make_student(db_session),
        c1,
        at(18),
        status=BookingStatus.CANCELLED_BY_ADMIN,
    )
    await make_booking(db_session, await make_student(db_session), s1, at(15, 30), end=at(17))
    await make_booking(db_session, await make_student(db_session), c2, at(17), end=at(17, 15))
    client = client_as(staff)

    body = await board(client)

    assert [v["venue_id"] for v in body["venues"]] == [c1.id, c2.id, s1.id]
    compared = 0
    for entry in body["venues"]:
        for slot in entry["slots"]:
            resp = await client.get(
                ROSTER, params={"venue_id": entry["venue_id"], "start": slot["start"]}
            )
            assert resp.status_code == 200, resp.text
            roster = resp.json()
            assert {k: roster[k] for k in ROSTER_ONLY_KEYS - {"server_time"}} == {
                k: entry[k] for k in ("venue_id", "venue_name", "sport_id", "sport_name")
            }
            assert roster["server_time"] == body["server_time"]
            roster_players = roster.pop("players")
            board_slot = dict(slot)
            board_players = board_slot.pop("players")
            assert {k: v for k, v in roster.items() if k not in ROSTER_ONLY_KEYS} == board_slot
            # The same players in the same order with every field: the roster panel reads them
            # from this response, with no roster request (#87).
            assert board_players == roster_players
            assert all(list(p) == PLAYER_KEYS for p in board_players)
            compared += 1
    # 12 hourly slots on Court 1; Court 2 splits 17:00 into 17:00-17:15, WSP, 17:45-18:00;
    # Squash has eight 90-minute slots.
    assert compared == 12 + 14 + 8
    assert sum(len(s["players"]) for v in body["venues"] for s in v["slots"]) == 9 + 1 + 1 + 1


# --- Acceptance: blocks, no-shows and cancellations ----------------------------------------


async def test_blocked_segments_have_the_reason_and_no_players(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session, capacity=4)
    await make_block(db_session, venue, at(18), at(19), reason="Practice")
    await make_block(db_session, venue, at(10, 15), at(10, 45), reason="WSP")
    # Saving the blocks cancelled these (preemption).
    for start in (at(18), at(10)):
        await make_booking(
            db_session,
            await make_student(db_session),
            venue,
            start,
            status=BookingStatus.CANCELLED_BY_ADMIN,
        )

    entry = venue_of(await board(client_as(staff)), venue)

    starts = [s["start"][11:16] for s in entry["slots"]]
    assert starts == [
        "08:00", "09:00", "10:00", "10:15", "10:45", *(f"{h}:00" for h in range(11, 20))
    ]  # fmt: skip
    blocked = {s["start"][11:16]: s for s in entry["slots"] if s["block_reason"] is not None}
    assert {k: v["block_reason"] for k, v in blocked.items()} == {
        "10:15": "WSP",
        "18:00": "Practice",
    }
    assert blocked["10:15"]["end"] == "2026-12-14T10:45:00+05:30"
    for slot in blocked.values():
        assert slot["players"] == []
        assert (slot["booked_count"], slot["spots_left"], slot["no_show_count"]) == (0, 4, 0)
    assert all(s["players"] == [] for s in entry["slots"])


async def test_no_shows_are_listed_and_counted_apart_from_bookings(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session, capacity=2)
    playing = await make_booking(db_session, await make_student(db_session), venue, at(15))
    absent = await make_booking(
        db_session, await make_student(db_session), venue, at(15), status=BookingStatus.NO_SHOW
    )
    await make_booking(
        db_session,
        await make_student(db_session),
        venue,
        at(15),
        status=BookingStatus.CANCELLED_BY_USER,
    )

    slot = slot_at(venue_of(await board(client_as(staff)), venue), at(15))

    assert [(p["booking_id"], p["status"]) for p in slot["players"]] == [
        (str(playing.id), "CONFIRMED"),
        (str(absent.id), "NO_SHOW"),
    ]
    assert (slot["booked_count"], slot["no_show_count"], slot["spots_left"]) == (1, 1, 1)
    assert (slot["is_now"], slot["is_past"]) == (False, True)


# --- Acceptance: which courts --------------------------------------------------------------


async def test_a_court_closed_at_two_shows_the_game_played_before_it_closed(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    sport = await make_sport(db_session, name="Badminton")
    closed = await make_venue(db_session, sport, name="Court 9", capacity=4)
    played = await make_booking(db_session, await make_student(db_session), closed, at(10))
    # Closing the court at 14:00 cancelled its later booking (#66).
    with_reason = await make_booking(
        db_session,
        await make_student(db_session),
        closed,
        at(16),
        status=BookingStatus.CANCELLED_BY_ADMIN,
        cancellation_reason="This court is closed.",
    )
    closed.is_active = False
    await db_session.flush()

    body = await board(client_as(staff))

    entry = venue_of(body, closed)
    assert entry["is_active"] is False
    booked = [(s["start"], p["booking_id"]) for s in entry["slots"] for p in s["players"]]
    assert booked == [("2026-12-14T10:00:00+05:30", str(played.id))]
    assert str(with_reason.id) not in json.dumps(body)
    assert slot_at(entry, at(16))["booked_count"] == 0
    assert len(entry["slots"]) == 12


async def test_closed_courts_without_games_that_day_are_left_out(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    sport = await make_sport(db_session)
    open_court = await court(db_session, sport=sport)
    await court(db_session, sport=sport, is_active=False)  # no bookings at all
    cancelled_only = await court(db_session, sport=sport, is_active=False)
    other_day = await court(db_session, sport=sport, is_active=False)
    await make_booking(
        db_session,
        await make_student(db_session),
        cancelled_only,
        at(9),
        status=BookingStatus.CANCELLED_BY_ADMIN,
    )
    await make_booking(db_session, await make_student(db_session), other_day, at(9, day=13))

    body = await board(client_as(staff))

    assert [v["venue_id"] for v in body["venues"]] == [open_court.id]


async def test_courts_of_a_closed_sport_show_only_with_games_and_as_inactive(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    closed_sport = await make_sport(db_session, name="Hockey", is_active=False)
    with_no_show = await make_venue(db_session, closed_sport, name="Turf", capacity=1)
    await make_venue(db_session, closed_sport, name="Old turf", capacity=1)
    absent = await make_booking(
        db_session,
        await make_student(db_session),
        with_no_show,
        at(16),
        status=BookingStatus.NO_SHOW,
    )

    body = await board(client_as(staff))

    [entry] = body["venues"]
    assert (entry["venue_id"], entry["is_active"]) == (with_no_show.id, False)
    assert slot_at(entry, at(16))["players"][0]["booking_id"] == str(absent.id)
    # Filtering by the closed sport answers too.
    assert (await board(client_as(staff), sport_id=closed_sport.id))["venues"] == body["venues"]


async def test_courts_are_ordered_by_sport_name_then_court_name(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    tennis = await make_sport(db_session, name="Tennis")
    badminton = await make_sport(db_session, name="Badminton")
    t1 = await make_venue(db_session, tennis, name="Court 1")
    b2 = await make_venue(db_session, badminton, name="Court 2")
    b1 = await make_venue(db_session, badminton, name="Court 1")
    b_closed = await make_venue(db_session, badminton, name="Court 0", is_active=False)
    await make_booking(db_session, await make_student(db_session), b_closed, at(9))

    body = await board(client_as(staff))

    assert [v["venue_id"] for v in body["venues"]] == [b_closed.id, b1.id, b2.id, t1.id]
    assert [v["is_active"] for v in body["venues"]] == [False, True, True, True]


async def test_sport_id_keeps_only_that_sports_courts(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    badminton = await make_sport(db_session, name="Badminton")
    tennis = await make_sport(db_session, name="Tennis")
    b1 = await make_venue(db_session, badminton, name="Court 1")
    b2 = await make_venue(db_session, badminton, name="Court 2")
    await make_venue(db_session, tennis, name="Court 1")
    client = client_as(staff)

    body = await board(client, sport_id=badminton.id)

    assert [v["venue_id"] for v in body["venues"]] == [b1.id, b2.id]
    assert {v["sport_id"] for v in body["venues"]} == {badminton.id}
    everything = await board(client)
    assert len(everything["venues"]) == 3
    assert everything["venues"][:2] == body["venues"]


async def test_a_known_sport_without_courts_on_the_board_is_empty_not_404(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    empty = await make_sport(db_session)
    closed_court_only = await make_sport(db_session)
    await court(db_session, sport=closed_court_only, is_active=False)
    client = client_as(staff)

    for sport in (empty, closed_court_only):
        body = await board(client, sport_id=sport.id)
        assert (body["venues"], body["now_slot_start"]) == ([], None)


@pytest.mark.parametrize("sport_id", [0, -1, 999_999, 2_147_483_647, -2_147_483_648])
async def test_an_unknown_sport_is_404(
    db_session: AsyncSession, client_as: ClientAs, staff: User, sport_id: int
) -> None:
    await court(db_session)

    resp = await client_as(staff).get(TODAY, params={"sport_id": sport_id})

    assert resp.status_code == 404
    assert resp.json() == SPORT_404


# --- Acceptance: who may call it -----------------------------------------------------------


async def test_all_three_staff_roles_get_the_same_response(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=4)
    await make_booking(db_session, await make_student(db_session), venue, at(16))
    await make_booking(
        db_session, await make_student(db_session), venue, at(16), status=BookingStatus.NO_SHOW
    )
    await make_block(db_session, venue, at(18), at(19), reason="Practice")
    bodies = []
    for role in (Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY):
        member = await make_staff(db_session, role=role)
        bodies.append(await board(client_as(member)))

    assert bodies[0] == bodies[1] == bodies[2]
    assert len(slot_at(bodies[0]["venues"][0], at(16))["players"]) == 2


async def test_a_student_gets_403_forbidden(db_session: AsyncSession, client_as: ClientAs) -> None:
    await make_settings(db_session)
    venue = await court(db_session)
    student = await make_student(db_session)
    await make_booking(db_session, student, venue, at(16))

    queries: list[dict[str, str | int]] = [
        {},
        {"date": "2026-12-14", "sport_id": venue.sport_id},
        {"sport_id": "x"},
    ]
    for params in queries:
        resp = await client_as(student).get(TODAY, params=params)
        assert resp.status_code == 403
        assert resp.json() == {
            "error_code": "FORBIDDEN",
            "message": "You don't have access to this.",
        }


async def test_signed_out_gets_401(db_session: AsyncSession, client: httpx.AsyncClient) -> None:
    await make_settings(db_session)

    resp = await client.get(TODAY)

    assert resp.status_code == 401
    assert resp.json()["error_code"] == "UNAUTHENTICATED"


# --- Acceptance: statement count and payload size ------------------------------------------


async def _fill(
    session: AsyncSession, courts: int, players: int, hours: range = range(8, 20)
) -> list[Venue]:
    """``courts`` courts of capacity 4 on two sports, ``players`` players in each of ``hours``."""
    sports = [await make_sport(session), await make_sport(session)]
    venues = [await court(session, capacity=4, sport=sports[i % 2]) for i in range(courts)]
    program = await make_program(session, name="Integrated M.B.A.")
    for venue in venues:
        for hour in hours:
            for _ in range(players):
                player = await make_student(session, program=program)
                await make_booking(session, player, venue, at(hour))
    return venues


async def test_a_request_costs_at_most_five_statements_whatever_the_size(
    db_session: AsyncSession, client_as: ClientAs, staff: User, statements: list[str]
) -> None:
    first = await court(db_session, capacity=4)
    client = client_as(staff)
    statements.clear()
    await board(client)
    small = len(statements)
    statements.clear()
    await board(client, sport_id=first.sport_id)
    filtered = len(statements)

    venues = await _fill(db_session, courts=6, players=3, hours=range(8, 19))
    marker = await make_staff(db_session, role=Role.SUPER_ADMIN)
    for venue in venues:
        await make_block(db_session, venue, at(19), at(20), reason="Practice")
        await make_booking(
            db_session,
            await make_student(db_session),
            venue,
            at(8),
            status=BookingStatus.NO_SHOW,
            no_show_by=marker.id,
        )
    closed = await court(db_session, is_active=False)
    await make_booking(db_session, await make_student(db_session), closed, at(9))
    statements.clear()
    body = await board(client)
    large = len(statements)
    statements.clear()
    await board(client, sport_id=venues[0].sport_id)
    large_filtered = len(statements)

    assert len(body["venues"]) == 8
    assert sum(len(s["players"]) for v in body["venues"] for s in v["slots"]) == 6 * 34 + 1
    # The session user, system_settings, the courts (with the sport check), blocks, bookings.
    assert small == filtered == large == large_filtered == 5


async def test_an_empty_board_skips_the_block_and_booking_queries(
    db_session: AsyncSession, client_as: ClientAs, staff: User, statements: list[str]
) -> None:
    sport = await make_sport(db_session)
    client = client_as(staff)
    statements.clear()

    await board(client, sport_id=sport.id)
    assert len(statements) == 3
    statements.clear()
    resp = await client.get(TODAY, params={"sport_id": 999_999})
    assert resp.status_code == 404
    assert len(statements) == 3


# --- Payload size: #63 asks for ~150 KB for 10 courts x 12 slots x 4 players ----------------


async def _representative_board(session: AsyncSession, client: httpx.AsyncClient) -> bytes:
    """10 courts x 12 slots x 4 ``CONFIRMED`` players with realistic names, emails, programme.

    ``created_at`` has microseconds, as a real booking's does. Returns the response body.
    """
    sports = [
        await make_sport(session, name="Badminton"),
        await make_sport(session, name="Table Tennis"),
    ]
    btech = await make_program(session, name="B.Tech")
    created = datetime(2026, 12, 14, 8, 2, 31, 482913, tzinfo=IST)
    n = 0
    for index in range(10):
        venue = await make_venue(session, sports[index % 2], name=f"Court {index + 1}")
        for hour in range(8, 20):
            for _ in range(4):
                n += 1
                player = await make_student(
                    session,
                    full_name=f"Aarav Patel{n:03d}",
                    email=f"aarav.p{n:03d}@ahduni.edu.in",
                    program=btech,
                    admission_year=2024,
                )
                await make_booking(session, player, venue, at(hour), created_at=created)
    resp = await client.get(TODAY)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    players = [p for v in body["venues"] for s in v["slots"] for p in s["players"]]
    assert len(players) == 480
    assert all(list(p) == PLAYER_KEYS for p in players)
    return resp.content


async def test_a_representative_board_of_ten_courts_of_four_players(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    """With the full roster player (#63): 205,345 bytes when measured, ~370 bytes a player.

    Not a server-side limit (none exists): the bounds catch a field creeping into a player or a
    slot, and keep api-design.md's figure honest.
    """
    content = await _representative_board(db_session, client_as(staff))

    assert len(content) < 210 * 1024, len(content)
    slot = dict(json.loads(content)["venues"][0]["slots"][0])
    assert len(json.dumps(slot.pop("players")[0], separators=(",", ":"))) < 400
    assert len(json.dumps(slot, separators=(",", ":"))) < 260


@pytest.mark.xfail(
    strict=True,
    reason=(
        "#63 asks for both the full RosterPlayer shape on the board and ~150 KB for 10 courts x "
        "12 slots x 4 players; with the full shape a representative board is ~200 KB (gzip is "
        "off for /api, #183). Product decision: raise the target, compress, or trim players "
        "after amending #63 and #87."
    ),
)
async def test_a_representative_board_meets_the_issues_150_kb_target(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    content = await _representative_board(db_session, client_as(staff))

    assert len(content) < 150 * 1024, len(content)


@pytest.mark.parametrize(
    ("char", "email_char", "ceiling"),
    [
        # Plain ASCII: what the longest names, emails and programmes really look like.
        pytest.param("x", "x", 600 * 1024, id="longest-ascii"),  # measured 595,459 bytes
        # The bytes each field can cost in JSON: a control character (storable, as Google gives
        # it) is written \u0001, 6 bytes; an email is printable ASCII, where \\ costs 2.
        pytest.param("\x01", "\\", 1950 * 1024, id="costliest-characters"),  # 1,948,249
    ],
)
async def test_a_board_with_every_text_field_at_its_longest(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: User,
    char: str,
    email_char: str,
    ceiling: int,
) -> None:
    """The same 10 x 12 x 4 board with every text field at its column's length (review P3).

    200-character player and no-show-marker names (``users.full_name``), 320-character emails
    (``users.email``), a 100-character programme (``programs.name``), 100-character courts and
    50-character sports, the largest ``INTEGER`` programme id, microsecond timestamps, and every
    player a marked ``NO_SHOW`` (the longest player: ``no_show_at`` and ``no_show_by_name``
    set). Not counted, because nothing bounds them: block reasons (``TEXT``; the blocks API will
    cap them) and no-shows whose spots were rebooked (a slot then lists more than its capacity).
    The server enforces no bound; the ceilings keep api-design.md's measured figures honest.
    """

    def text(length: int, suffix: str = "") -> str:
        return char * (length - len(suffix)) + suffix

    def name() -> str:  # two words, so the initials have two letters
        return f"{text(99)} {text(100)}"

    sports = [await make_sport(db_session, name=text(50, str(i))) for i in range(2)]
    programme = await make_program(db_session, name=text(100), id=2_147_483_647)
    marker = await make_staff(db_session, role=Role.RECEPTION_ADMIN, full_name=name())
    created = datetime(2026, 12, 14, 8, 2, 31, 482913, tzinfo=IST)
    n = 0
    for index in range(10):
        venue = await make_venue(db_session, sports[index % 2], name=text(100, f"{index:02d}"))
        for hour in range(8, 20):
            for _ in range(4):
                n += 1
                local = email_char * (320 - len("@ahduni.edu.in") - 3) + f"{n:03d}"
                player = await make_student(
                    db_session,
                    full_name=name(),
                    email=f"{local}@ahduni.edu.in",
                    program=programme,
                    admission_year=2024,
                )
                await make_booking(
                    db_session,
                    player,
                    venue,
                    at(hour),
                    status=BookingStatus.NO_SHOW,
                    no_show_at=at(hour, 12).replace(second=31, microsecond=482913),
                    no_show_by=marker.id,
                    created_at=created,
                )
    assert len(player.email) == 320 and len(player.full_name or "") == 200

    resp = await client_as(staff).get(TODAY)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    players = [p for v in body["venues"] for s in v["slots"] for p in s["players"]]
    assert len(players) == 480
    assert players[0]["full_name"] == name() and players[0]["no_show_by_name"] == name()
    assert players[0]["program"] == {"id": 2_147_483_647, "name": text(100)}
    assert len(resp.content) < ceiling, len(resp.content)


# --- Time: date, Now marker ----------------------------------------------------------------


async def test_the_date_defaults_to_today_in_ist(
    db_session: AsyncSession, client_as: ClientAs, staff: User, frozen_time: FreezeTime
) -> None:
    venue = await court(db_session)
    early = await make_booking(db_session, await make_student(db_session), venue, at(8, day=15))
    # 00:30 IST on the 15th is still the 14th in UTC.
    frozen_time("2026-12-14T19:00:00Z")

    body = await board(client_as(staff))

    assert (body["date"], body["server_time"]) == ("2026-12-15", "2026-12-15T00:30:00+05:30")
    assert slot_at(venue_of(body, venue), at(8, day=15))["players"][0]["booking_id"] == str(
        early.id
    )
    assert body["now_slot_start"] is None


async def test_now_slot_start_is_the_earliest_slot_running_now(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    hourly = await court(db_session)
    long_slots = await court(
        db_session, sport=await make_sport(db_session, slot_duration_override=90)
    )

    body = await board(client_as(staff))

    assert body["now_slot_start"] == "2026-12-14T15:30:00+05:30"
    now_slots = {
        v["venue_id"]: [s["start"] for s in v["slots"] if s["is_now"]] for v in body["venues"]
    }
    assert now_slots == {
        hourly.id: ["2026-12-14T16:00:00+05:30"],
        long_slots.id: ["2026-12-14T15:30:00+05:30"],
    }


async def test_a_blocked_segment_running_now_counts_for_the_now_marker(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session)
    await make_block(db_session, venue, at(16, 15), at(16, 45), reason="Practice")

    body = await board(client_as(staff))

    assert body["now_slot_start"] == "2026-12-14T16:15:00+05:30"
    [now_slot] = [s for s in venue_of(body, venue)["slots"] if s["is_now"]]
    assert now_slot["block_reason"] == "Practice"


@pytest.mark.parametrize(
    "clock", ["2026-12-14T07:59:00+05:30", "2026-12-14T20:00:00+05:30", "2026-12-14T23:30:00+05:30"]
)
async def test_now_slot_start_is_null_outside_opening_hours(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: User,
    frozen_time: FreezeTime,
    clock: str,
) -> None:
    venue = await court(db_session)
    frozen_time(clock)

    body = await board(client_as(staff), date="2026-12-14")

    assert body["now_slot_start"] is None
    assert not any(s["is_now"] for s in venue_of(body, venue)["slots"])


async def test_another_date_shows_its_bookings_and_blocks_without_a_now_marker(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session)
    ahead = await make_booking(db_session, await make_student(db_session), venue, at(9, day=16))
    await make_block(db_session, venue, at(18, day=16), at(19, day=16), reason="WSP")
    played = await make_booking(db_session, await make_student(db_session), venue, at(9, day=10))
    await make_booking(db_session, await make_student(db_session), venue, at(16))
    client = client_as(staff)

    future = await board(client, date="2026-12-16")
    past = await board(client, date="2026-12-10")

    assert (future["date"], future["now_slot_start"], past["now_slot_start"]) == (
        "2026-12-16",
        None,
        None,
    )
    f_entry, p_entry = venue_of(future, venue), venue_of(past, venue)
    assert slot_at(f_entry, at(9, day=16))["players"][0]["booking_id"] == str(ahead.id)
    assert slot_at(f_entry, at(18, day=16))["block_reason"] == "WSP"
    assert slot_at(p_entry, at(9, day=10))["players"][0]["booking_id"] == str(played.id)
    assert not any(s["is_now"] or s["is_past"] for s in f_entry["slots"])
    assert all(s["is_past"] and not s["is_now"] for s in p_entry["slots"])
    assert sum(len(s["players"]) for s in f_entry["slots"] + p_entry["slots"]) == 2


async def test_settings_changes_apply_on_the_next_poll(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session)
    client = client_as(staff)
    assert slot_at(venue_of(await board(client), venue), at(16))["no_show_allowed_from"] == (
        "2026-12-14T16:10:00+05:30"
    )

    await make_settings(
        db_session, opening_time=time(8, 10), closing_time=time(20, 0), no_show_after_mins=25
    )

    entry = venue_of(await board(client), venue)
    assert entry["slots"][-1]["start"] == "2026-12-14T19:10:00+05:30"
    assert entry["slots"][-1]["end"] == "2026-12-14T20:00:00+05:30"
    assert slot_at(entry, at(16, 10))["no_show_allowed_from"] == "2026-12-14T16:35:00+05:30"


# --- Input validation and the edges of the calendar ----------------------------------------


@pytest.mark.parametrize(
    "params",
    [
        {"date": ""},
        {"date": "2026-02-30"},
        {"date": "14-12-2026"},
        {"date": "today"},
        {"date": "2026-12-14T10:00:00+05:30"},
        {"date": "10000-01-01"},
        {"date": "2026-12-14' OR '1'='1"},
        {"sport_id": ""},
        {"sport_id": "x"},
        {"sport_id": "1.5"},
        {"sport_id": "1;DROP TABLE sports"},
        {"sport_id": str(2**31)},
        {"sport_id": str(-(2**31) - 1)},
    ],
)
async def test_malformed_parameters_are_422(
    client_as: ClientAs, staff: User, params: dict[str, str]
) -> None:
    resp = await client_as(staff).get(TODAY, params=params)

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize(
    "value",
    [
        "0",  # Pydantic's lax parsing read this as 1970-01-01
        "1797244200",  # a Unix time
        "1797120000",  # a Unix time at midnight UTC (2026-12-13), which lax parsing accepted
        "86400",
        "-1",
        "20261213",
        "2026-12-13T00:00",
        "2026-12-13T00:00:00",
        "2026-12-13T00:00:00Z",
        "2026-12-13T00:00:00+05:30",
        "2026-12-13 00:00",
        "2026-W50-1",
        "2026-347",
        " 2026-12-13",
        "2026-12-13 ",
        "2026-12-13\n",
        "+2026-12-13",
        "2026-1-3",
        "2026/12/13",
        "13-12-2026",
        "1.5",
        "0x7ea",
        "\uff12\uff10\uff12\uff16-\uff11\uff12-\uff11\uff13",  # full-width digits
        "\u0662\u0660\u0662\u0666-\u0661\u0662-\u0661\u0663",  # Arabic-Indic digits
        "2026-12-13\x00",
        "0000-01-01",
        "2026-13-01",
        "2026-12-32",
        "2026-12-13" * 1000,
    ],
)
async def test_only_a_plain_yyyy_mm_dd_date_is_accepted(
    client_as: ClientAs, staff: User, value: str
) -> None:
    """``date`` is ``YYYY-MM-DD`` with ASCII digits, nothing else (review: ``?date=0``)."""
    resp = await client_as(staff).get(TODAY, params={"date": value})

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


async def test_a_plain_date_and_a_leap_day_are_accepted(client_as: ClientAs, staff: User) -> None:
    client = client_as(staff)

    assert (await board(client, date="2026-12-13"))["date"] == "2026-12-13"
    assert (await board(client, date="2028-02-29"))["date"] == "2028-02-29"


async def test_the_first_and_last_dates_of_the_calendar_are_answered(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session)
    client = client_as(staff)

    last = venue_of(await board(client, date="9999-12-31"), venue)
    first = venue_of(await board(client, date="0001-01-01"), venue)

    assert last["slots"][-1]["no_show_allowed_from"] == "9999-12-31T19:10:00+05:30"
    # Year 1 is answered too (tzdata gives Asia/Kolkata its local mean time offset that far back).
    assert first["slots"][-1]["start"].startswith("0001-01-01T19:00:00+05:")


async def test_a_no_show_time_past_the_end_of_the_calendar_is_422_not_500(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    await make_settings(
        db_session, opening_time=time(23, 0), closing_time=time(23, 59), no_show_after_mins=60
    )
    await court(db_session)

    resp = await client_as(staff).get(TODAY, params={"date": "9999-12-31"})

    assert resp.status_code == 422
    assert resp.json() == {
        "error_code": "VALIDATION_ERROR",
        "message": "We can't show the board for that date. Pick an earlier date.",
    }


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_other_methods_are_405(client_as: ClientAs, staff: User, method: str) -> None:
    resp = await client_as(staff).request(method, TODAY)

    assert resp.status_code == 405
    assert resp.json()["error_code"] == "METHOD_NOT_ALLOWED"


# --- Privacy -------------------------------------------------------------------------------


async def test_names_and_emails_are_never_logged(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: User,
    caplog: pytest.LogCaptureFixture,
) -> None:
    venue = await court(db_session)
    player = await make_student(db_session, full_name="Zoya Mehta", email="zoya.m@ahduni.edu.in")
    await make_booking(db_session, player, venue, at(16))

    with caplog.at_level(logging.DEBUG, logger="app"):
        body = await board(client_as(staff))

    assert slot_at(venue_of(body, venue), at(16))["players"][0]["full_name"] == "Zoya Mehta"
    [access] = [r for r in caplog.records if r.name == "app.access"]
    assert access.__dict__["user_id"] == str(staff.id)
    assert "Zoya" not in caplog.text
    assert "zoya.m" not in caplog.text


async def test_no_id_card_data_in_the_payload(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session)
    player = await make_student(db_session)
    await make_booking(db_session, player, venue, at(16))

    resp = await client_as(staff).get(TODAY)

    assert player.id_card_front_path is not None and player.id_card_back_path is not None
    assert player.id_card_front_path not in resp.text
    assert player.id_card_back_path not in resp.text
    assert "id-card" not in resp.text and "id_card" not in resp.text
