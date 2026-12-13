"""Adversarial inputs and edges for ``GET /api/v1/admin/bookings/today`` (#63).

The documented behaviour is in test_admin_today_board_api.py; here each attack that the board
withstands is pinned so it keeps withstanding it. Clock: Monday 2026-12-14 16:20 IST unless a
test moves it. Default settings: 08:00-20:00, 60-minute slots.
"""

from collections.abc import Iterator
from datetime import datetime
from typing import Any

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
TODAY = "/api/v1/admin/bookings/today"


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
async def venue(db_session: AsyncSession) -> Venue:
    return await make_venue(db_session, await make_sport(db_session, name="Badminton"))


@pytest.fixture
def statements(db_session: AsyncSession) -> Iterator[list[str]]:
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


def player_ids(body: dict[str, Any]) -> list[str]:
    return [p["booking_id"] for v in body["venues"] for s in v["slots"] for p in s["players"]]


# --- IST midnight and slot boundaries, to the microsecond ----------------------------------


@pytest.mark.parametrize(
    ("clock", "day", "now_slot_start"),
    [
        ("2026-12-14T18:29:59.999999Z", "2026-12-14", None),  # 23:59:59.999999 IST
        ("2026-12-14T18:30:00Z", "2026-12-15", None),  # 00:00 IST on the 15th
        ("2026-12-14T02:30:00Z", "2026-12-14", "2026-12-14T08:00:00+05:30"),  # opening
        ("2026-12-14T16:59:59.999999+05:30", "2026-12-14", "2026-12-14T16:00:00+05:30"),
        ("2026-12-14T17:00:00+05:30", "2026-12-14", "2026-12-14T17:00:00+05:30"),
        ("2026-12-14T19:59:59.999999+05:30", "2026-12-14", "2026-12-14T19:00:00+05:30"),
    ],
)
async def test_the_default_date_and_now_marker_at_each_boundary(
    client_as: ClientAs,
    staff: User,
    venue: Venue,
    frozen_time: FreezeTime,
    clock: str,
    day: str,
    now_slot_start: str | None,
) -> None:
    frozen_time(clock)

    body = (await client_as(staff).get(TODAY)).json()

    assert (body["date"], body["now_slot_start"]) == (day, now_slot_start)
    assert body["server_time"].endswith("+05:30")
    slots = body["venues"][0]["slots"]
    running = [s["start"] for s in slots if s["is_now"]]
    assert running == ([now_slot_start] if now_slot_start else [])
    if now_slot_start:  # every earlier slot is over, every later one still to come
        index = [s["start"] for s in slots].index(now_slot_start)
        assert all(s["is_past"] for s in slots[:index])
        assert not any(s["is_past"] for s in slots[index:])


# --- Parameters: repeated, extra, lax integers, other paths --------------------------------


async def test_repeated_parameters_answer_for_the_last_value_only(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    first = await make_venue(db_session, await make_sport(db_session))
    second = await make_venue(db_session, await make_sport(db_session))
    theirs = await make_booking(db_session, await make_student(db_session), first, at(9, day=15))
    mine = await make_booking(db_session, await make_student(db_session), second, at(9, day=16))

    resp = await client_as(staff).get(
        f"{TODAY}?date=2026-12-15&date=2026-12-16&sport_id={first.sport_id}"
        f"&sport_id={second.sport_id}"
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["date"] == "2026-12-16"
    assert [v["venue_id"] for v in body["venues"]] == [second.id]
    assert player_ids(body) == [str(mine.id)]
    assert str(theirs.id) not in resp.text


async def test_a_repeated_parameter_with_one_malformed_value_is_judged_on_the_last(
    client_as: ClientAs, staff: User
) -> None:
    client = client_as(staff)

    good_last = await client.get(f"{TODAY}?date=0&date=2026-12-15")
    bad_last = await client.get(f"{TODAY}?date=2026-12-15&date=0")

    assert good_last.status_code == 200 and good_last.json()["date"] == "2026-12-15"
    assert bad_last.status_code == 422


@pytest.mark.parametrize(
    "extra",
    [
        {"q": "Aarav"},
        {"search": "Aarav"},
        {"name": "Aarav"},
        {"venue_id": "1"},
        {"start": "2026-12-14T16:00:00+05:30"},
        {"date_": "0"},
    ],
)
async def test_unknown_parameters_filter_nothing(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: User,
    venue: Venue,
    extra: dict[str, str],
) -> None:
    """There is no server-side name search: the page filters ``players`` itself (#63)."""
    aarav = await make_student(db_session, full_name="Aarav Patel")
    zoya = await make_student(db_session, full_name="Zoya Mehta")
    await make_booking(db_session, aarav, venue, at(16))
    await make_booking(db_session, zoya, venue, at(16))
    client = client_as(staff)

    plain = await client.get(TODAY)
    with_extra = await client.get(TODAY, params=extra)

    assert with_extra.status_code == 200
    assert with_extra.json() == plain.json()
    assert len(player_ids(with_extra.json())) == 2


@pytest.mark.parametrize("spelling", ["{id}", " {id}", "+{id}", "0{id}", "{id}.0"])
async def test_lax_integer_spellings_of_sport_id_name_that_sport(
    client_as: ClientAs, staff: User, venue: Venue, spelling: str
) -> None:
    """The same lax integer parsing as the roster's ``venue_id`` (main's #55 attack tests)."""
    resp = await client_as(staff).get(
        TODAY, params={"sport_id": spelling.format(id=venue.sport_id)}
    )

    assert resp.status_code == 200, resp.text
    assert [v["venue_id"] for v in resp.json()["venues"]] == [venue.id]


@pytest.mark.parametrize(
    "sport_id", ["1e3", "0x1", "\u0661", "true", "[1]", "1,2", "%00", "1\x00", "-0.5"]
)
async def test_non_integer_sport_ids_are_422(
    client_as: ClientAs, staff: User, sport_id: str
) -> None:
    resp = await client_as(staff).get(TODAY, params={"sport_id": sport_id})

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


async def test_a_validation_error_never_echoes_the_value(client_as: ClientAs, staff: User) -> None:
    resp = await client_as(staff).get(TODAY, params={"date": "<script>zoya.m@ahduni</script>"})

    assert resp.status_code == 422
    assert "script" not in resp.text and "zoya" not in resp.text


async def test_a_trailing_slash_and_head_or_options_never_serve_the_board(
    db_session: AsyncSession, client_as: ClientAs, staff: User, venue: Venue
) -> None:
    await make_booking(db_session, await make_student(db_session), venue, at(16))
    client = client_as(staff)

    head = await client.head(TODAY)
    options = await client.options(TODAY)
    slash = await client.get(f"{TODAY}/")

    assert head.status_code == 405
    assert options.status_code == 405
    assert slash.status_code in {307, 404}
    assert "players" not in slash.text


# --- Payload: hostile text, players beyond capacity -----------------------------------------


async def test_names_with_json_and_html_metacharacters_come_back_exactly(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await make_venue(db_session, capacity=6)
    names = [
        'Zoya "the wall" Mehta',
        "Back\\slash </script><script>alert(1)</script>",
        "Line\nbreak\ttab\x01ctl",
        "‮RTL override",
        "Ünïcødé 名前 🏸",
    ]
    for name in names:
        await make_booking(
            db_session, await make_student(db_session, full_name=name), venue, at(16)
        )

    resp = await client_as(staff).get(TODAY)

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/json"
    slot = next(s for s in resp.json()["venues"][0]["slots"] if s["start"] == at(16).isoformat())
    assert sorted(p["full_name"] for p in slot["players"]) == sorted(names)


async def test_a_rebooked_no_show_spot_lists_more_players_than_the_capacity(
    db_session: AsyncSession, client_as: ClientAs, staff: User
) -> None:
    venue = await make_venue(db_session, capacity=1)
    absent = await make_booking(
        db_session,
        await make_student(db_session),
        venue,
        at(16),
        status=BookingStatus.NO_SHOW,
        no_show_at=at(16, 11),
    )
    walk_in = await make_booking(db_session, await make_student(db_session), venue, at(16))

    body = (await client_as(staff).get(TODAY)).json()

    slot = next(s for s in body["venues"][0]["slots"] if s["start"] == at(16).isoformat())
    assert [p["booking_id"] for p in slot["players"]] == [str(walk_in.id), str(absent.id)]
    assert (slot["capacity"], slot["booked_count"], slot["no_show_count"]) == (1, 1, 1)
    assert slot["spots_left"] == 0


async def test_a_no_show_kept_under_a_later_block_is_listed_with_the_reason(
    db_session: AsyncSession, client_as: ClientAs, staff: User, venue: Venue
) -> None:
    absent = await make_booking(
        db_session,
        await make_student(db_session),
        venue,
        at(10),
        status=BookingStatus.NO_SHOW,
        no_show_at=at(10, 12),
    )
    await make_block(db_session, venue, at(10), at(11), reason="Maintenance")

    body = (await client_as(staff).get(TODAY)).json()

    slot = next(s for s in body["venues"][0]["slots"] if s["start"] == at(10).isoformat())
    assert slot["block_reason"] == "Maintenance"
    assert [p["booking_id"] for p in slot["players"]] == [str(absent.id)]
    assert (slot["booked_count"], slot["no_show_count"]) == (0, 1)


# --- Read-only ------------------------------------------------------------------------------


async def test_the_board_only_reads_never_locks_or_writes(
    db_session: AsyncSession,
    client_as: ClientAs,
    staff: User,
    venue: Venue,
    statements: list[str],
) -> None:
    await make_block(db_session, venue, at(9), at(10))
    await make_booking(db_session, await make_student(db_session), venue, at(16))
    client = client_as(staff)
    statements.clear()

    resp = await client.get(TODAY, params={"sport_id": venue.sport_id})

    assert resp.status_code == 200
    sent = [s.lstrip().upper() for s in statements]
    assert len(sent) == 5
    assert all(s.startswith("SELECT") for s in sent)
    assert not any("FOR UPDATE" in s or "FOR SHARE" in s or "FOR NO KEY" in s for s in sent)
    assert not db_session.new and not db_session.dirty
