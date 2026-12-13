"""Adversarial tests for ``GET /api/v1/admin/bookings/roster`` (#55): every attack that held.

Clock: Monday 2026-12-14 16:20 IST. Default settings: 08:00-20:00, 60-minute slots, walk-in
cutoff 15, ``no_show_after_mins`` 10. The functional contract is in test_admin_roster_api.py;
this file pins how the endpoint behaves under odd input, across courts and sports, at the edges
of the IST day, with many rows, and what never reaches the logs or the payload.
"""

import logging
from collections.abc import Iterator
from datetime import datetime, time
from typing import Any

import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST
from app.models import User, Venue
from app.models.enums import BookingStatus, Role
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

NOW = "2026-12-14T16:20:00+05:30"
ROSTER = "/api/v1/admin/bookings/roster"
SLOT_404 = {"error_code": "NOT_FOUND", "message": "We couldn't find that slot."}
COURT_404 = {"error_code": "NOT_FOUND", "message": "We couldn't find that court."}
SIXTEEN_IST = "2026-12-14T16:00:00+05:30"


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
async def venue(db_session: AsyncSession, staff: User) -> Venue:
    return await make_venue(db_session, capacity=4)


async def get(client: httpx.AsyncClient, venue_id: int | str, start: str) -> httpx.Response:
    return await client.get(ROSTER, params={"venue_id": venue_id, "start": start})


async def roster(client: httpx.AsyncClient, venue: Venue, start: datetime | str) -> dict[str, Any]:
    value = start.isoformat() if isinstance(start, datetime) else start
    resp = await get(client, venue.id, value)
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


def ids(body: dict[str, Any]) -> list[str]:
    return [player["booking_id"] for player in body["players"]]


# --- start: every spelling of one instant names the same slot ------------------------------


@pytest.mark.parametrize(
    "start",
    [
        "2026-12-14T16:15:00+05:45",  # Nepal's offset, no DST anywhere: 10:30 UTC
        "2026-12-14T10:30:00-00:00",  # RFC 3339 "unknown local offset" is still UTC
        "2026-12-14T10:30:00+00:00",
        "2026-12-14T10:30:00Z",
        "2026-12-14t10:30:00z",  # lower-case separators
        "2026-12-14 10:30:00Z",  # space instead of T
        "2026-12-14T10:30Z",  # no seconds
        "2026-12-14T10:30:00.000Z",
        "2026-12-14T16:00:00+0530",  # basic-format offset
        "2026-12-14T00:30:00-10:00",  # a local date of the 14th, far west
        "2026-12-13T22:30:00-12:00",  # the local date is the 13th; the IST date is the 14th
        "1797244200",  # Unix seconds (decision 4: read as UTC)
        "1797244200.0",
        "1797244200000",  # Pydantic reads values past 2e10 as milliseconds
    ],
)
async def test_every_spelling_of_the_slot_start_names_the_same_slot(
    client_as: ClientAs, staff: User, venue: Venue, start: str
) -> None:
    body = await roster(client_as(staff), venue, start)

    assert (body["start"], body["end"]) == (SIXTEEN_IST, "2026-12-14T17:00:00+05:30")


@pytest.mark.parametrize(
    "start",
    [
        "2026-12-14T16:00:00+23:59",  # the widest offset Python accepts: 21:31 IST on the 13th
        "1797244200.5",  # half a second past the slot start
        "1797244199",
        "0",  # 1970-01-01 05:30 IST, before opening
        "-1",
        "2026-12-14T00:00:00+05:30",  # IST midnight, before opening
        "2026-12-13T18:30:00Z",  # the same instant in UTC (the previous UTC date)
        "2026-12-14T16:00:00.999999999+05:30",  # nanoseconds are cut to .999999, not rounded up
    ],
)
async def test_valid_instants_that_are_not_slot_starts_are_404(
    client_as: ClientAs, staff: User, venue: Venue, start: str
) -> None:
    resp = await get(client_as(staff), venue.id, start)

    assert (resp.status_code, resp.json()) == (404, SLOT_404)


@pytest.mark.parametrize(
    "start",
    [
        "2026-12-14T16:00:60+05:30",  # a leap second
        "2026-12-14T24:00:00+05:30",
        "2026-12-14T16:00:00+24:00",
        "2026-12-14T16:00:00+05:30:00",
        "2026-12-14T16:00:00+05",
        "2026-02-29T16:00:00+05:30",  # not a leap year
        "2026-W51-1T16:00:00+05:30",  # ISO week date
        "2026-348T16:00:00+05:30",  # ISO ordinal date
        "+2026-12-14T16:00:00+05:30",
        " 2026-12-14T16:00:00+05:30",
        "2026-12-14T16:00:00+05:30 ",
        "2026-12-14T16:00:00+05:30\x00",
        "\x00",
        "\uff11\uff17\uff19\uff17\uff12\uff14\uff14\uff12\uff10\uff10",  # full-width digits
        "1e10",
        "inf",
        "-inf",
        "nan",
        "99999999999999999999",
        "-99999999999999999999",
        "true",
        "[]",
        "{}",
        "2026-12-14T16:00:00+05:30' OR '1'='1",
        "%",
        "x" * 10_000,
    ],
)
async def test_malformed_starts_are_422_never_500(
    client_as: ClientAs, staff: User, venue: Venue, start: str
) -> None:
    resp = await get(client_as(staff), venue.id, start)

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


async def test_the_ist_midnight_slot_is_found_from_the_previous_utc_date(
    db_session: AsyncSession, client_as: ClientAs, staff: User, venue: Venue
) -> None:
    await make_settings(db_session, opening_time=time(0, 0), closing_time=time(23, 0))
    first = await make_booking(db_session, await make_student(db_session), venue, at(0))
    await make_booking(db_session, await make_student(db_session), venue, at(0, day=13))
    await make_booking(db_session, await make_student(db_session), venue, at(22, day=13))

    body = await roster(client_as(staff), venue, "2026-12-13T18:30:00Z")

    assert (body["start"], body["end"]) == (
        "2026-12-14T00:00:00+05:30",
        "2026-12-14T01:00:00+05:30",
    )
    assert ids(body) == [str(first.id)]
    assert (body["is_now"], body["is_past"]) == (False, True)


async def test_year_one_is_404_never_500(
    db_session: AsyncSession, client_as: ClientAs, staff: User, venue: Venue
) -> None:
    await make_settings(
        db_session, opening_time=time(0, 0), closing_time=time(23, 0), slot_duration_mins=30
    )
    client = client_as(staff)

    # Asia/Kolkata had no +05:30 in year 1 (local mean time, +05:53:28), so no offset that ISO
    # 8601 can spell lands on a slot start; IST midnight of year 1 is not even on the calendar
    # in UTC. Both are a plain 404, never an OverflowError.
    for start in ("0001-01-01T00:00:00Z", "0001-01-01T00:00:00+05:30", "0001-01-01T08:00:00+05:30"):
        resp = await get(client, venue.id, start)
        assert (resp.status_code, resp.json()) == (404, SLOT_404), start


# --- venue_id: odd spellings, repeats, other courts and sports -----------------------------


@pytest.mark.parametrize("spelling", ["{id}", " {id}", "+{id}", "0{id}", "{id}.0"])
async def test_lax_integer_spellings_of_venue_id_name_that_court(
    client_as: ClientAs, staff: User, venue: Venue, spelling: str
) -> None:
    resp = await get(client_as(staff), spelling.format(id=venue.id), SIXTEEN_IST)

    assert resp.status_code == 200, resp.text
    assert resp.json()["venue_id"] == venue.id


@pytest.mark.parametrize(
    "venue_id",
    ["", "1e3", "0x1", "0b1", "\u0661", "1\x00", "true", "null", "[1]", "1,2", "1 2", "9" * 400],
)
async def test_non_integer_venue_ids_are_422(
    client_as: ClientAs, staff: User, venue_id: str
) -> None:
    resp = await get(client_as(staff), venue_id, SIXTEEN_IST)

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


async def test_repeated_parameters_answer_for_the_last_value_only(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    first = await make_venue(db_session, capacity=4)
    second = await make_venue(db_session, capacity=4)
    theirs = await make_booking(db_session, await make_student(db_session), first, at(16))
    mine = await make_booking(db_session, await make_student(db_session), second, at(17))

    resp = await client_as(staff).get(
        f"{ROSTER}?venue_id={first.id}&venue_id={second.id}"
        "&start=2026-12-14T16:00:00%2B05:30&start=2026-12-14T17:00:00%2B05:30"
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["venue_id"], body["start"]) == (second.id, "2026-12-14T17:00:00+05:30")
    assert ids(body) == [str(mine.id)]
    assert str(theirs.id) not in resp.text


async def test_a_court_never_lists_another_courts_or_sports_players(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    badminton = await make_sport(db_session)
    squash = await make_sport(db_session, slot_duration_override=90)
    mine = await make_venue(db_session, badminton, capacity=4)
    same_sport = await make_venue(db_session, badminton, capacity=4)
    other_sport = await make_venue(db_session, squash, capacity=4)
    player = await make_student(db_session)
    listed = await make_booking(db_session, player, mine, at(15))
    # The same student, the same time, on two other courts (one of another sport).
    await make_booking(db_session, player, same_sport, at(15))
    await make_booking(
        db_session, player, other_sport, at(15, 30), end=at(17), status=BookingStatus.NO_SHOW
    )
    client = client_as(staff)

    body = await roster(client, mine, at(15))
    assert ids(body) == [str(listed.id)]
    assert (body["venue_id"], body["sport_id"]) == (mine.id, badminton.id)
    # The squash court's 90-minute slot start does not exist on the badminton court...
    assert (await get(client, mine.id, at(15, 30).isoformat())).json() == SLOT_404
    # ...and the badminton court's 15:00 does not exist on the squash court.
    assert (await get(client, other_sport.id, at(15).isoformat())).json() == SLOT_404
    squash_body = await roster(client, other_sport, at(15, 30))
    assert (squash_body["venue_id"], squash_body["sport_id"]) == (other_sport.id, squash.id)
    assert squash_body["no_show_count"] == 1 and squash_body["booked_count"] == 0


@pytest.mark.parametrize("venue_id", [2_147_483_647, -2_147_483_648])
async def test_the_int4_edges_are_a_court_404(
    client_as: ClientAs, staff: User, venue_id: int
) -> None:
    resp = await get(client_as(staff), venue_id, SIXTEEN_IST)

    assert (resp.status_code, resp.json()) == (404, COURT_404)


async def test_a_trailing_slash_and_head_or_options_never_serve_the_roster(
    client_as: ClientAs, staff: User, venue: Venue
) -> None:
    client = client_as(staff)
    params: dict[str, str | int] = {"venue_id": venue.id, "start": SIXTEEN_IST}

    head = await client.head(ROSTER, params=params)
    options = await client.options(ROSTER, params=params)
    slash = await client.get(f"{ROSTER}/", params=params)

    assert head.status_code == 405
    assert options.status_code == 405
    assert slash.status_code in {307, 404}
    assert "players" not in slash.text


# --- Bookings that cross segments, rebooked no-shows, lowered capacity ---------------------


async def test_a_booking_spanning_three_segments_is_listed_in_each_and_partial_ones_once(
    db_session: AsyncSession, client_as: ClientAs, staff: User, venue: Venue
) -> None:
    # A NO_SHOW of the whole hour, marked before a block split the hour into three segments.
    whole = await make_booking(
        db_session, await make_student(db_session), venue, at(17), status=BookingStatus.NO_SHOW
    )
    await make_block(db_session, venue, at(17, 15), at(17, 45), reason="Practice")
    early = await make_booking(
        db_session, await make_student(db_session), venue, at(17), end=at(17, 15)
    )
    late = await make_booking(
        db_session, await make_student(db_session), venue, at(17, 45), end=at(18)
    )
    client = client_as(staff)

    before = await roster(client, venue, at(17))
    blocked = await roster(client, venue, at(17, 15))
    after = await roster(client, venue, at(17, 45))
    next_hour = await roster(client, venue, at(18))

    assert ids(before) == [str(early.id), str(whole.id)]
    assert ids(blocked) == [str(whole.id)]
    assert ids(after) == [str(late.id), str(whole.id)]
    assert next_hour["players"] == []  # 18:00 touches 17:45-18:00 but does not overlap it
    assert [(b["booked_count"], b["no_show_count"]) for b in (before, blocked, after)] == [
        (1, 1),
        (0, 1),
        (1, 1),
    ]
    assert blocked["block_reason"] == "Practice"


async def test_a_rebooked_no_show_spot_lists_both_and_counts_one(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    court = await make_venue(db_session, capacity=1)
    absent = await make_booking(
        db_session,
        await make_student(db_session),
        court,
        at(16),
        status=BookingStatus.NO_SHOW,
        spot_no=1,
        no_show_at=at(16, 10),
    )
    walk_in = await make_booking(
        db_session, await make_student(db_session), court, at(16), spot_no=1, created_at=at(16, 12)
    )

    body = await roster(client_as(staff), court, at(16))

    assert ids(body) == [str(walk_in.id), str(absent.id)]
    assert [p["spot_no"] for p in body["players"]] == [1, 1]
    assert (body["capacity"], body["booked_count"], body["spots_left"]) == (1, 1, 0)
    assert body["no_show_count"] == 1


async def test_a_capacity_lowered_below_the_bookings_keeps_everyone_and_zero_spots(
    db_session: AsyncSession, client_as: ClientAs, staff: User, venue: Venue
) -> None:
    players = [await make_booking(db_session, await make_student(db_session), venue, at(16))]
    players += [await make_booking(db_session, await make_student(db_session), venue, at(16))]
    players += [await make_booking(db_session, await make_student(db_session), venue, at(16))]
    venue.capacity = 1
    await db_session.commit()

    body = await roster(client_as(staff), venue, at(16))

    assert ids(body) == [str(b.id) for b in players]
    assert (body["capacity"], body["booked_count"], body["spots_left"]) == (1, 3, 0)


# --- Names: initials for unusual names, and nothing in the logs ----------------------------


@pytest.mark.parametrize(
    ("full_name", "initials"),
    [
        ("😀 Patel", "😀P"),  # an astral character stays whole
        ("\U0001d49clice \U0001d4b5eta", "\U0001d49c\U0001d4b5"),
        ("محمد علي", "مع"),  # RTL: first letter of each word in logical order
        ("Élodie Ørsted", "ÉØ"),  # precomposed
        ("E\u0301lodie Ørsted", "EØ"),  # decomposed: the first code point, as initials.ts
        ("\u00a0\u3000\t\n", "Q"),  # whitespace only (NBSP, ideographic space): the email
        ("anaïs\u3000de\u00a0la  fontaine", "AF"),
        ("O'Brien-Smith", "O"),
    ],
)
async def test_initials_of_unusual_names(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: User,
    venue: Venue,
    full_name: str,
    initials: str,
) -> None:
    player = await make_student(db_session, full_name=full_name, email="quinn.k@ahduni.edu.in")
    await make_booking(db_session, player, venue, at(16))

    [entry] = (await roster(client_as(staff), venue, at(16)))["players"]

    assert entry["initials"] == initials
    assert entry["full_name"] == full_name


async def test_names_and_emails_never_reach_any_logger_on_any_outcome(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: User,
    venue: Venue,
    caplog: pytest.LogCaptureFixture,
) -> None:
    marker = await make_staff(db_session, role=Role.RECEPTION_ADMIN, full_name="Ravi Kumar")
    player = await make_student(
        db_session, full_name="Zoya Mehta", email="zoya.mehta@ahduni.edu.in"
    )
    await make_booking(
        db_session, player, venue, at(16), status=BookingStatus.NO_SHOW, no_show_by=marker.id
    )
    client = client_as(staff)

    with caplog.at_level(logging.DEBUG):  # the root logger: every library, not only "app"
        ok = await get(client, venue.id, SIXTEEN_IST)
        missing_slot = await get(client, venue.id, "2026-12-14T16:30:00+05:30")
        missing_court = await get(client, 2_000_000, SIXTEEN_IST)
        malformed = await get(client, venue.id, "zoya.mehta@ahduni.edu.in")
        forbidden = await get(client_as(player), venue.id, SIXTEEN_IST)

    assert [r.status_code for r in (ok, missing_slot, missing_court, malformed, forbidden)] == [
        200,
        404,
        404,
        422,
        403,
    ]
    assert "Zoya Mehta" in ok.text and "Ravi Kumar" in ok.text
    # httpx is the test's own client logging the URL it sent; everything else is the server.
    server = [record for record in caplog.records if not record.name.startswith("httpx")]
    assert {record.name for record in server} >= {"app.access"}
    for secret in ("Zoya", "Mehta", "zoya.mehta", "Ravi Kumar"):
        assert all(secret not in record.getMessage() for record in server)
        assert all(secret not in str(record.__dict__) for record in server)


async def test_the_payload_has_only_documented_keys_and_no_card_or_session_data(
    db_session: AsyncSession, client_as: ClientAs, staff: User, venue: Venue
) -> None:
    player = await make_student(db_session)
    await make_booking(db_session, player, venue, at(16))

    resp = await get(client_as(staff), venue.id, SIXTEEN_IST)

    text = resp.text
    for column in (
        "id_card",
        "consent",
        "verification",
        "verified_until",
        "role",
        "last_sign_in",
        "cancellation_reason",
        "webp",
    ):
        assert column not in text
    assert player.id_card_front_path is not None
    assert player.id_card_front_path.split("/")[-1] not in text


# --- Query budget at the HTTP level ---------------------------------------------------------


@pytest.fixture
def statements(db_session: AsyncSession) -> Iterator[list[str]]:
    """Every SQL statement sent on the test's connection, without savepoint bookkeeping."""
    sent: list[str] = []

    def count(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if not statement.lstrip().upper().startswith(("SAVEPOINT", "RELEASE", "ROLLBACK")):
            sent.append(statement)

    assert db_session.bind is not None
    raw = db_session.bind.sync_connection  # type: ignore[union-attr]
    event.listen(raw, "before_cursor_execute", count)
    try:
        yield sent
    finally:
        event.remove(raw, "before_cursor_execute", count)


async def test_the_request_costs_five_selects_however_full_the_slot(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: User,
    venue: Venue,
    statements: list[str],
) -> None:
    client = client_as(staff)
    statements.clear()
    await roster(client, venue, at(16))
    empty = list(statements)

    marker = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    venue.capacity = 40
    await db_session.commit()
    for _ in range(30):
        await make_booking(db_session, await make_student(db_session), venue, at(16))
    for _ in range(10):
        await make_booking(
            db_session,
            await make_student(db_session),
            venue,
            at(16),
            status=BookingStatus.NO_SHOW,
            no_show_by=marker.id,
        )
    await make_block(db_session, venue, at(18), at(19))
    statements.clear()
    body = await roster(client, venue, at(16))
    full = list(statements)

    assert len(body["players"]) == 40
    # user, settings, court + sport, blocks, bookings + players + programmes + markers
    assert len(empty) == len(full) == 5
    assert all(s.lstrip().upper().startswith("SELECT") for s in full)
    assert not any("FOR UPDATE" in s.upper() or "FOR SHARE" in s.upper() for s in full)
