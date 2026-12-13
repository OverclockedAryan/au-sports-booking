"""``GET /api/v1/admin/bookings/roster`` (#55) against PostgreSQL with a frozen clock.

Clock: Monday 2026-12-14 16:20 IST, inside the 16:00-17:00 slot. Default settings: 08:00-20:00,
60-minute slots, walk-in cutoff 15, ``no_show_after_mins`` 10. The role x endpoint matrix itself
is in tests/authz; ``build_rosters`` called directly is in tests/services/test_roster.py.
"""

import logging
from datetime import datetime, time
from typing import Any

import httpx
import pytest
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
ROSTER = "/api/v1/admin/bookings/roster"
COURT_404 = {"error_code": "NOT_FOUND", "message": "We couldn't find that court."}
SLOT_404 = {"error_code": "NOT_FOUND", "message": "We couldn't find that slot."}
PLAYER_KEYS = {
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
}


def at(h: int, m: int = 0, day: int = 14) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=IST)


@pytest.fixture(autouse=True)
def _clock(frozen_time: FreezeTime) -> None:
    frozen_time(NOW)


@pytest.fixture
async def staff(db_session: AsyncSession) -> User:
    await make_settings(db_session)
    return await make_staff(db_session, role=Role.VIEW_ONLY)


async def get(client: httpx.AsyncClient, venue_id: int, start: datetime | str) -> httpx.Response:
    value = start.isoformat() if isinstance(start, datetime) else start
    return await client.get(ROSTER, params={"venue_id": venue_id, "start": value})


async def roster(client: httpx.AsyncClient, venue: Venue, start: datetime) -> dict[str, Any]:
    resp = await get(client, venue.id, start)
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


async def court(
    session: AsyncSession, capacity: int = 4, sport: Sport | None = None, **fields: Any
) -> Venue:
    return await make_venue(
        session, sport or await make_sport(session), capacity=capacity, **fields
    )


# --- The documented example and the acceptance case ---------------------------------------


async def test_three_confirmed_one_no_show_one_cancelled(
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
    second, third, absent, cancelled = [await make_student(db_session) for _ in range(4)]
    marker = await make_staff(db_session, role=Role.RECEPTION_ADMIN, full_name="Ravi Kumar")
    # Inserted out of spot order: the roster sorts CONFIRMED players by spot_no.
    b3 = await make_booking(db_session, third, venue, at(16), spot_no=3, created_at=at(11))
    b1 = await make_booking(db_session, aarav, venue, at(16), spot_no=1, created_at=at(9, 12))
    b2 = await make_booking(db_session, second, venue, at(16), spot_no=2, created_at=at(10))
    no_show = await make_booking(
        db_session,
        absent,
        venue,
        at(16),
        status=BookingStatus.NO_SHOW,
        spot_no=4,
        no_show_at=at(16, 12),
        no_show_by=marker.id,
        created_at=at(8, 30),
    )
    await make_booking(db_session, cancelled, venue, at(16), status=BookingStatus.CANCELLED_BY_USER)
    await make_booking(
        db_session, cancelled, venue, at(16), status=BookingStatus.CANCELLED_BY_ADMIN
    )

    resp = await get(client_as(staff), venue.id, at(16))

    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    players = body.pop("players")
    assert body == {
        "venue_id": venue.id,
        "venue_name": "Court 1",
        "sport_id": badminton.id,
        "sport_name": "Badminton",
        "start": "2026-12-14T16:00:00+05:30",
        "end": "2026-12-14T17:00:00+05:30",
        "capacity": 4,
        "booked_count": 3,
        "spots_left": 1,
        "no_show_count": 1,
        "block_reason": None,
        "no_show_allowed_from": "2026-12-14T16:10:00+05:30",
        "is_now": True,
        "is_past": False,
        "server_time": NOW,
    }
    assert [p["booking_id"] for p in players] == [str(b.id) for b in (b1, b2, b3, no_show)]
    assert [(p["status"], p["spot_no"]) for p in players] == [
        ("CONFIRMED", 1),
        ("CONFIRMED", 2),
        ("CONFIRMED", 3),
        ("NO_SHOW", 4),
    ]
    assert all(set(p) == PLAYER_KEYS for p in players)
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
    assert players[3]["user_id"] == str(absent.id)
    assert players[3]["no_show_at"] == "2026-12-14T16:12:00+05:30"
    assert players[3]["no_show_by_name"] == "Ravi Kumar"
    assert players[3]["created_at"] == "2026-12-14T08:30:00+05:30"
    assert str(cancelled.id) not in resp.text


async def test_no_shows_follow_confirmed_players_by_no_show_time(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session, capacity=4)
    late = await make_booking(
        db_session,
        await make_student(db_session),
        venue,
        at(16),
        status=BookingStatus.NO_SHOW,
        no_show_at=at(16, 15),
    )
    early = await make_booking(
        db_session,
        await make_student(db_session),
        venue,
        at(16),
        status=BookingStatus.NO_SHOW,
        no_show_at=at(16, 11),
    )
    playing = await make_booking(db_session, await make_student(db_session), venue, at(16))

    body = await roster(client_as(staff), venue, at(16))

    assert [p["booking_id"] for p in body["players"]] == [
        str(playing.id),
        str(early.id),
        str(late.id),
    ]
    assert (body["booked_count"], body["no_show_count"], body["spots_left"]) == (1, 2, 3)
    assert body["players"][1]["no_show_by_name"] is None


async def test_a_player_without_name_or_programme(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session, capacity=1)
    player = await make_student(
        db_session, full_name=None, email="kunal.shah@ahduni.edu.in", program=None
    )
    await make_booking(db_session, player, venue, at(17))

    [entry] = (await roster(client_as(staff), venue, at(17)))["players"]

    assert entry["full_name"] is None
    assert entry["initials"] == "K"
    assert entry["program"] is None
    assert entry["email"] == "kunal.shah@ahduni.edu.in"


# --- Who may call it -----------------------------------------------------------------------


async def test_all_three_staff_roles_get_identical_data(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session)
    venue = await court(db_session, capacity=4)
    await make_booking(db_session, await make_student(db_session), venue, at(16))
    await make_booking(
        db_session, await make_student(db_session), venue, at(16), status=BookingStatus.NO_SHOW
    )
    bodies = []
    for role in (Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY):
        member = await make_staff(db_session, role=role)
        bodies.append(await roster(client_as(member), venue, at(16)))

    assert bodies[0] == bodies[1] == bodies[2]
    assert len(bodies[0]["players"]) == 2


async def test_a_student_gets_403_forbidden(db_session: AsyncSession, client_as: ClientAs) -> None:
    await make_settings(db_session)
    venue = await court(db_session)
    student = await make_student(db_session)
    await make_booking(db_session, student, venue, at(16))

    queries: list[dict[str, str | int]] = [{"venue_id": venue.id, "start": at(16).isoformat()}, {}]
    for params in queries:
        resp = await client_as(student).get(ROSTER, params=params)
        assert resp.status_code == 403
        assert resp.json() == {
            "error_code": "FORBIDDEN",
            "message": "You don't have access to this.",
        }


async def test_signed_out_gets_401(db_session: AsyncSession, client: httpx.AsyncClient) -> None:
    await make_settings(db_session)
    venue = await court(db_session)

    resp = await get(client, venue.id, at(16))

    assert resp.status_code == 401
    assert resp.json()["error_code"] == "UNAUTHENTICATED"


# --- Which slot: blocks, segment starts, 404s -----------------------------------------------


async def test_a_blocked_slot_has_its_reason_and_no_players(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session, capacity=4)
    await make_block(db_session, venue, at(18), at(19), reason="Practice")
    # Saving the block cancelled the slot's bookings (preemption).
    await make_booking(
        db_session,
        await make_student(db_session),
        venue,
        at(18),
        status=BookingStatus.CANCELLED_BY_ADMIN,
    )

    body = await roster(client_as(staff), venue, at(18))

    assert body["block_reason"] == "Practice"
    assert body["players"] == []
    assert (body["booked_count"], body["spots_left"], body["no_show_count"]) == (0, 4, 0)
    assert body["no_show_allowed_from"] == "2026-12-14T18:10:00+05:30"


async def test_a_no_show_the_block_did_not_cancel_stays_listed(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session, capacity=4)
    absent = await make_booking(
        db_session, await make_student(db_session), venue, at(15), status=BookingStatus.NO_SHOW
    )
    await make_block(db_session, venue, at(15), at(16), reason="WSP")

    body = await roster(client_as(staff), venue, at(15))

    assert body["block_reason"] == "WSP"
    assert [p["booking_id"] for p in body["players"]] == [str(absent.id)]
    assert (body["booked_count"], body["no_show_count"]) == (0, 1)


async def test_segments_of_a_partly_blocked_slot_each_have_a_roster(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session, capacity=4)
    await make_block(db_session, venue, at(17, 15), at(17, 45), reason="Practice")
    client = client_as(staff)

    before = await roster(client, venue, at(17))
    blocked = await roster(client, venue, at(17, 15))
    after = await roster(client, venue, at(17, 45))

    assert (before["end"], before["block_reason"]) == ("2026-12-14T17:15:00+05:30", None)
    assert (blocked["end"], blocked["block_reason"]) == ("2026-12-14T17:45:00+05:30", "Practice")
    assert (after["end"], after["block_reason"]) == ("2026-12-14T18:00:00+05:30", None)
    resp = await get(client, venue.id, at(17, 30))
    assert (resp.status_code, resp.json()) == (404, SLOT_404)


@pytest.mark.parametrize(
    "start",
    [
        "2026-12-14T16:30:00+05:30",  # inside a slot
        "2026-12-14T16:00:00.000001+05:30",
        "2026-12-14T07:00:00+05:30",  # before opening
        "2026-12-14T20:00:00+05:30",  # closing time
        "2026-12-14T23:00:00+05:30",
        "2026-12-14T16:00:00+05:00",  # 16:30 IST
        "0001-01-01T00:00:00+14:00",  # its IST time is before year 1
        "9999-12-31T23:59:59-12:00",  # its IST time is after year 9999
    ],
)
async def test_a_start_that_is_not_a_slot_start_is_404(
    db_session: AsyncSession, client_as: ClientAs, staff: User, start: str
) -> None:
    venue = await court(db_session)

    resp = await get(client_as(staff), venue.id, start)

    assert resp.status_code == 404, resp.text
    assert resp.json() == SLOT_404


@pytest.mark.parametrize("venue_id", [0, -1, 2_147_483_647])
async def test_an_unknown_court_is_404(client_as: ClientAs, staff: User, venue_id: int) -> None:
    resp = await get(client_as(staff), venue_id, at(16))

    assert resp.status_code == 404
    assert resp.json() == COURT_404


async def test_the_court_404_comes_before_the_slot_check(client_as: ClientAs, staff: User) -> None:
    resp = await get(client_as(staff), 999_999, "2026-12-14T16:30:00+05:30")

    assert resp.json() == COURT_404


async def test_a_start_in_another_offset_names_the_same_slot(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session)
    client = client_as(staff)

    in_utc = await roster(client, venue, datetime.fromisoformat("2026-12-14T10:30:00Z"))
    in_ist = await roster(client, venue, at(16))

    assert in_utc == in_ist
    assert in_utc["start"] == "2026-12-14T16:00:00+05:30"


async def test_inactive_courts_and_sports_are_still_answered(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    closed = await court(db_session, capacity=4, is_active=False)
    absent = await make_booking(
        db_session, await make_student(db_session), closed, at(16), status=BookingStatus.NO_SHOW
    )
    ended = await make_booking(db_session, await make_student(db_session), closed, at(9))
    old_sport = await make_sport(db_session, is_active=False)
    on_old_sport = await court(db_session, capacity=1, sport=old_sport)
    client = client_as(staff)

    assert [p["booking_id"] for p in (await roster(client, closed, at(16)))["players"]] == [
        str(absent.id)
    ]
    assert [p["booking_id"] for p in (await roster(client, closed, at(9)))["players"]] == [
        str(ended.id)
    ]
    assert (await roster(client, on_old_sport, at(16)))["players"] == []


async def test_only_this_court_and_slot_are_listed(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    sport = await make_sport(db_session)
    venue = await court(db_session, sport=sport)
    neighbour = await court(db_session, sport=sport)
    mine = await make_booking(db_session, await make_student(db_session), venue, at(16))
    await make_booking(db_session, await make_student(db_session), neighbour, at(16))
    await make_booking(db_session, await make_student(db_session), venue, at(15))
    await make_booking(db_session, await make_student(db_session), venue, at(17))
    await make_booking(db_session, await make_student(db_session), venue, at(16, day=15))

    body = await roster(client_as(staff), venue, at(16))

    assert [p["booking_id"] for p in body["players"]] == [str(mine.id)]


async def test_a_booking_kept_from_a_longer_slot_length_shows_in_each_slot_it_overlaps(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session, capacity=4)
    kept = await make_booking(
        db_session, await make_student(db_session), venue, at(16), end=at(17, 30)
    )
    client = client_as(staff)

    for hour in (16, 17):
        body = await roster(client, venue, at(hour))
        assert [p["booking_id"] for p in body["players"]] == [str(kept.id)]
        assert body["booked_count"] == 1
    assert (await roster(client, venue, at(18)))["players"] == []


async def test_a_sport_slot_length_override_sets_the_slot_starts(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    sport = await make_sport(db_session, slot_duration_override=90)
    venue = await court(db_session, sport=sport)
    client = client_as(staff)

    body = await roster(client, venue, at(15, 30))

    assert body["end"] == "2026-12-14T17:00:00+05:30"
    assert (await get(client, venue.id, at(16))).status_code == 404


# --- Time fields ---------------------------------------------------------------------------


async def test_is_now_and_is_past(
    db_session: AsyncSession, client_as: ClientAs, staff: User, frozen_time: FreezeTime
) -> None:
    venue = await court(db_session)
    client = client_as(staff)

    flags = {h: (await roster(client, venue, at(h))) for h in (15, 16, 17)}
    assert {h: (b["is_now"], b["is_past"]) for h, b in flags.items()} == {
        15: (False, True),
        16: (True, False),
        17: (False, False),
    }

    frozen_time("2026-12-14T17:00:00+05:30")
    ended = await roster(client, venue, at(16))
    started = await roster(client, venue, at(17))
    assert (ended["is_now"], ended["is_past"]) == (False, True)
    assert (started["is_now"], started["is_past"]) == (True, False)
    assert started["server_time"] == "2026-12-14T17:00:00+05:30"


async def test_another_day_is_answered_with_the_current_slot_pattern(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session)
    tomorrow = await make_booking(db_session, await make_student(db_session), venue, at(9, day=15))

    body = await roster(client_as(staff), venue, at(9, day=15))

    assert [p["booking_id"] for p in body["players"]] == [str(tomorrow.id)]
    assert (body["is_now"], body["is_past"]) == (False, False)


async def test_no_show_allowed_from_follows_a_settings_change_on_the_next_request(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session)
    client = client_as(staff)
    assert (await roster(client, venue, at(16)))["no_show_allowed_from"] == (
        "2026-12-14T16:10:00+05:30"
    )

    await make_settings(db_session, no_show_after_mins=25)

    assert (await roster(client, venue, at(16)))["no_show_allowed_from"] == (
        "2026-12-14T16:25:00+05:30"
    )


async def test_hours_change_moves_the_slot_starts(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await court(db_session)
    await make_settings(db_session, opening_time=time(8, 10), closing_time=time(20, 0))
    client = client_as(staff)

    assert (await get(client, venue.id, at(16))).status_code == 404
    short_last = await roster(client, venue, at(19, 10))
    assert short_last["end"] == "2026-12-14T20:00:00+05:30"


async def test_the_last_calendar_slot_does_not_overflow_into_a_500(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    await make_settings(
        db_session, opening_time=time(23, 0), closing_time=time(23, 59), no_show_after_mins=60
    )
    venue = await court(db_session)

    resp = await get(client_as(staff), venue.id, "9999-12-31T23:00:00+05:30")

    assert resp.status_code == 404
    assert resp.json() == SLOT_404


# --- Input validation ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"venue_id": "1"},
        {"start": "2026-12-14T16:00:00+05:30"},
        {"venue_id": "1", "start": "2026-12-14T16:00:00"},  # naive
        {"venue_id": "1", "start": "2026-12-14T16:00:00 05:30"},  # an unencoded "+"
        {"venue_id": "1", "start": "2026-12-14"},
        {"venue_id": "1", "start": "yesterday"},
        {"venue_id": "1", "start": "2026-12-14T16:00:00+05:30" * 50},
        {"venue_id": "x", "start": "2026-12-14T16:00:00+05:30"},
        {"venue_id": "1.5", "start": "2026-12-14T16:00:00+05:30"},
        {"venue_id": "1;DROP TABLE venues", "start": "2026-12-14T16:00:00+05:30"},
        {"venue_id": str(2**31), "start": "2026-12-14T16:00:00+05:30"},
        {"venue_id": str(-(2**31) - 1), "start": "2026-12-14T16:00:00+05:30"},
    ],
)
async def test_malformed_parameters_are_422(
    client_as: ClientAs, staff: User, params: dict[str, str]
) -> None:
    resp = await client_as(staff).get(ROSTER, params=params)

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_other_methods_are_405(
    db_session: AsyncSession, client_as: ClientAs, staff: User, method: str
) -> None:
    venue = await court(db_session)

    resp = await client_as(staff).request(
        method, ROSTER, params={"venue_id": venue.id, "start": at(16).isoformat()}
    )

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
        body = await roster(client_as(staff), venue, at(16))

    assert body["players"][0]["email"] == "zoya.m@ahduni.edu.in"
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

    resp = await get(client_as(staff), venue.id, at(16))

    assert player.id_card_front_path is not None and player.id_card_back_path is not None
    assert player.id_card_front_path not in resp.text
    assert player.id_card_back_path not in resp.text
    assert "id-card" not in resp.text and "id_card" not in resp.text
