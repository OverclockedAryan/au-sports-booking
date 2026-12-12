"""``GET /api/v1/admin/home`` (#62) against PostgreSQL with a frozen clock.

Clock: Friday 2026-12-11 15:50 IST unless a test moves it. Settings: the documented defaults
(08:00-20:00, 60-minute slots, walk-in cutoff 15, ``expiry_reminder_days`` 30, ``id_approver_roles``
Super admin + Reception admin) unless a test changes them. The database starts empty, so every
expected number is worked out by hand from the rows each test inserts.

Who sees what (api-design.md "Home & Numbers", permissions.md §2): ``ids_waiting`` needs
``review_ids`` (the roles in ``id_approver_roles``), ``upcoming_blocks`` needs ``block_courts``
(Super admin and Reception admin since #146). The other keys are for every staff role.
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any

import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST, now_utc
from app.models import AdminBlock, Booking, Sport, User, Venue
from app.models.enums import BookingStatus, Role, VerificationStatus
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

CONFIRMED = BookingStatus.CONFIRMED
NO_SHOW = BookingStatus.NO_SHOW
CANCELLED_BY_USER = BookingStatus.CANCELLED_BY_USER
CANCELLED_BY_ADMIN = BookingStatus.CANCELLED_BY_ADMIN

TOP_KEYS = {"date", "server_time", "ids_waiting", "starting_soon", "upcoming_blocks", "today"}
TODAY_KEYS = {
    "bookings_today",
    "bookings_same_weekday_last_week",
    "players_on_court_now",
    "courts_in_use_now",
    "courts_active",
    "no_shows_today",
    "cancellations_today",
    "spots_offered_today",
    "spots_free_today",
    "access_ending_soon",
}


def at(h: int, m: int = 0, day: int = 11) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=IST)


def iso(h: int, m: int = 0, day: int = 11) -> str:
    return at(h, m, day).isoformat()


@pytest.fixture
def clock(frozen_time: FreezeTime) -> FrozenClock:
    return frozen_time(NOW)


@pytest.fixture
async def staff(db_session: AsyncSession, clock: FrozenClock) -> dict[Role, User]:
    """The settings row with its defaults and one signed-in member of each staff role."""
    await make_settings(db_session)
    return {
        role: await make_staff(db_session, role=role)
        for role in (Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY)
    }


async def home_as(client: httpx.AsyncClient) -> dict[str, Any]:
    resp = await client.get(HOME)
    assert resp.status_code == 200, resp.text
    body = dict(resp.json())
    assert set(body) == TOP_KEYS
    assert set(body["today"]) == TODAY_KEYS
    return body


async def home(client_as: ClientAs, user: User) -> dict[str, Any]:
    return await home_as(client_as(user))


# --- The hand-computed fixture --------------------------------------------------------------


@dataclass
class World:
    badminton: Sport
    table_tennis: Sport
    court_1: Venue
    court_2: Venue
    court_3: Venue
    table_1: Venue
    practice: AdminBlock
    wsp_tomorrow: AdminBlock
    tournament: list[AdminBlock]
    series_id: uuid.UUID
    students: list[User]


async def build_world(session: AsyncSession) -> World:
    """Two open sports with four open courts (one a whole court), plus a closed court and a court
    of a closed sport; blocks, today's bookings (cancellations and a no-show among them), last
    week's, the ID queue and students whose access ends soon."""
    badminton = await make_sport(session, name="Badminton")
    table_tennis = await make_sport(session, name="Table tennis")
    hockey = await make_sport(session, name="Hockey", is_active=False)
    court_1 = await make_venue(session, badminton, name="Court 1", capacity=4)
    court_2 = await make_venue(session, badminton, name="Court 2", capacity=4)
    court_3 = await make_venue(session, badminton, name="Court 3", capacity=1)
    await make_venue(session, badminton, name="Court 4", capacity=4, is_active=False)
    table_1 = await make_venue(session, table_tennis, name="Table 1", capacity=2)
    await make_venue(session, hockey, name="Ground", capacity=1)

    admin = await make_staff(session, role=Role.SUPER_ADMIN)
    series_id = uuid.uuid4()
    practice = await make_block(
        session, court_2, at(16), at(18), reason="Inter-college practice", created_by=admin
    )
    # Ended this morning: still takes a slot off today's offer, but is not "upcoming".
    await make_block(session, table_1, at(9), at(10), reason="WSP", created_by=admin)
    wsp_tomorrow = await make_block(
        session,
        table_1,
        at(8, day=12),
        at(9, 30, day=12),
        reason="WSP",
        recurrence_group_id=series_id,
        created_by=admin,
    )
    tournament = [
        await make_block(
            session, court, at(16, day=13), at(18, day=13), reason="Tournament", created_by=admin
        )
        for court in (court_1, court_3)
    ]
    # Starts within 7 days of now (before 2026-12-18 15:50): counted, but only 3 items are shown.
    await make_block(
        session,
        table_1,
        at(8, day=18),
        at(9, 30, day=18),
        reason="WSP",
        recurrence_group_id=series_id,
        created_by=admin,
    )
    # Starts more than 7 days ahead: not counted.
    await make_block(
        session, court_1, at(8, day=19), at(9, day=19), reason="Later", created_by=admin
    )

    students = [await make_student(session) for _ in range(12)]
    a, b, c, d, e, f, g, h, i, j, k, extra = students
    await make_booking(session, a, court_1, at(10))  # earlier today
    for player in (a, b, c):
        await make_booking(session, player, court_1, at(15))  # playing now
    await make_booking(session, d, court_1, at(15), status=NO_SHOW)
    await make_booking(session, e, court_3, at(15))  # the whole court, playing now
    for player in (f, g, h):
        await make_booking(session, player, court_1, at(16))
    await make_booking(session, i, table_1, at(16))
    await make_booking(session, b, court_1, at(12), status=CANCELLED_BY_USER)
    # Cancelled by the practice block (its reason), and by staff for another reason.
    await make_booking(
        session, j, court_2, at(16), status=CANCELLED_BY_ADMIN, cancellation_reason=practice.reason
    )
    await make_booking(
        session, k, court_2, at(17), status=CANCELLED_BY_ADMIN, cancellation_reason=practice.reason
    )
    await make_booking(
        session, extra, court_2, at(16), status=CANCELLED_BY_ADMIN, cancellation_reason="Repairs"
    )
    # Friday last week, and yesterday.
    for player, status in ((a, CONFIRMED), (b, CONFIRMED), (c, NO_SHOW), (d, CANCELLED_BY_USER)):
        await make_booking(session, player, court_1, at(16, day=4), status=status)
    await make_booking(session, a, court_1, at(16, day=10))

    # The ID queue: two waiting; one still on onboarding (no photos) and one rejected are not.
    await make_student(session, status=VerificationStatus.PENDING, id_card_uploaded_at=at(12, 30))
    await make_student(session, status=VerificationStatus.PENDING, id_card_uploaded_at=at(10, 48))
    await make_student(session, status=VerificationStatus.PENDING, with_id_card=False)
    await make_student(session, status=VerificationStatus.REVOKED)

    # Access ending within expiry_reminder_days (30): today and today + 30 count.
    for last_day in (date(2026, 12, 11), date(2027, 1, 10), date(2027, 1, 11), date(2026, 12, 10)):
        await make_student(session, verified_until=last_day)
    await make_student(
        session, status=VerificationStatus.EXPIRED, verified_until=date(2026, 12, 20)
    )

    return World(
        badminton=badminton,
        table_tennis=table_tennis,
        court_1=court_1,
        court_2=court_2,
        court_3=court_3,
        table_1=table_1,
        practice=practice,
        wsp_tomorrow=wsp_tomorrow,
        tournament=tournament,
        series_id=series_id,
        students=students,
    )


def expected_home(world: World) -> dict[str, Any]:
    """What a Super admin gets for ``build_world`` at 15:50, worked out by hand.

    Spots offered: Court 1 12 slots x 4 = 48; Court 2 10 open slots (16:00-18:00 blocked) x 4 =
    40; Court 3 12 x 1 = 12; Table 1 11 open slots (09:00-10:00 blocked) x 2 = 22; 122 in all.
    Spots free (16:00-20:00; the 15:00 slot has 10 minutes left, under the cutoff): Court 1
    1 + 3 x 4 = 13, Court 2 2 x 4 = 8, Court 3 4 x 1 = 4, Table 1 1 + 3 x 2 = 7; 32 in all.
    """
    w = world
    return {
        "date": "2026-12-11",
        "server_time": NOW,
        "ids_waiting": {"count": 2, "oldest_waiting_since": iso(10, 48)},
        "starting_soon": {
            "start": iso(16),
            "games": 2,
            "players": 4,
            "spots_free": 3,
            "slots": [
                {
                    "venue_id": w.court_1.id,
                    "venue_name": "Court 1",
                    "sport_id": w.badminton.id,
                    "sport_name": "Badminton",
                    "end": iso(17),
                    "capacity": 4,
                    "booked_count": 3,
                    "spots_left": 1,
                },
                {
                    "venue_id": w.court_3.id,
                    "venue_name": "Court 3",
                    "sport_id": w.badminton.id,
                    "sport_name": "Badminton",
                    "end": iso(17),
                    "capacity": 1,
                    "booked_count": 0,
                    "spots_left": 1,
                },
                {
                    "venue_id": w.table_1.id,
                    "venue_name": "Table 1",
                    "sport_id": w.table_tennis.id,
                    "sport_name": "Table tennis",
                    "end": iso(17),
                    "capacity": 2,
                    "booked_count": 1,
                    "spots_left": 1,
                },
            ],
        },
        "upcoming_blocks": {
            "count_next_7_days": 4,
            "items": [
                {
                    "block_ids": [str(w.practice.id)],
                    "recurrence_group_id": None,
                    "block_date": "2026-12-11",
                    "start": iso(16),
                    "end": iso(18),
                    "reason": "Inter-college practice",
                    "venue_names": ["Badminton · Court 2"],
                    "students_notified": 2,
                },
                {
                    "block_ids": [str(w.wsp_tomorrow.id)],
                    "recurrence_group_id": str(w.series_id),
                    "block_date": "2026-12-12",
                    "start": iso(8, day=12),
                    "end": iso(9, 30, day=12),
                    "reason": "WSP",
                    "venue_names": ["Table tennis · Table 1"],
                    "students_notified": 0,
                },
                {
                    "block_ids": [str(block.id) for block in w.tournament],
                    "recurrence_group_id": None,
                    "block_date": "2026-12-13",
                    "start": iso(16, day=13),
                    "end": iso(18, day=13),
                    "reason": "Tournament",
                    "venue_names": ["Badminton · Court 1", "Badminton · Court 3"],
                    "students_notified": 0,
                },
            ],
        },
        "today": {
            # Court 1: 10:00, three at 15:00 and the no-show, three at 16:00; Court 3 15:00;
            # Table 1 16:00. Cancelled bookings never count.
            "bookings_today": 10,
            "bookings_same_weekday_last_week": 3,
            "players_on_court_now": 4,
            "courts_in_use_now": 2,
            "courts_active": 4,
            "no_shows_today": 1,
            "cancellations_today": 4,
            "spots_offered_today": 122,
            "spots_free_today": 32,
            "access_ending_soon": 2,
        },
    }


# --- Per role -------------------------------------------------------------------------------


async def test_super_admin_gets_every_card_with_hand_computed_numbers(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    world = await build_world(db_session)

    resp = await client_as(staff[Role.SUPER_ADMIN]).get(HOME)

    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    assert resp.json() == expected_home(world)
    # Aggregates only: no student's name, email or id anywhere in the response.
    for student in world.students:
        for value in (student.full_name, student.email, str(student.id)):
            assert value is not None
            assert value not in resp.text


async def test_reception_admin_gets_ids_and_blocks_while_listed(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    """Reception admins approve IDs by default and block courts (#146), so they see both cards."""
    world = await build_world(db_session)

    assert await home(client_as, staff[Role.RECEPTION_ADMIN]) == expected_home(world)


async def test_view_only_gets_no_ids_or_blocks_card(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    world = await build_world(db_session)

    body = await home(client_as, staff[Role.VIEW_ONLY])

    assert body == expected_home(world) | {"ids_waiting": None, "upcoming_blocks": None}


async def test_reception_admin_loses_the_ids_card_on_the_next_request(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    world = await build_world(db_session)
    reception = client_as(staff[Role.RECEPTION_ADMIN])
    assert (await home_as(reception))["ids_waiting"] == {
        "count": 2,
        "oldest_waiting_since": iso(10, 48),
    }

    await make_settings(db_session, id_approver_roles=["super_admin"])

    body = await home_as(reception)
    assert body["ids_waiting"] is None
    # Blocking courts does not depend on the setting.
    assert body["upcoming_blocks"] == expected_home(world)["upcoming_blocks"]
    assert (await home(client_as, staff[Role.SUPER_ADMIN]))["ids_waiting"] is not None


async def test_students_and_signed_out_callers_are_refused(
    db_session: AsyncSession, client_as: ClientAs, client: httpx.AsyncClient, clock: FrozenClock
) -> None:
    await make_settings(db_session)
    student = await make_student(db_session)

    resp = await client_as(student).get(HOME)
    assert resp.status_code == 403
    assert resp.json() == {"error_code": "FORBIDDEN", "message": "You don't have access to this."}

    resp = await client.get(HOME)
    assert resp.status_code == 401
    assert resp.json()["error_code"] == "UNAUTHENTICATED"


async def test_an_empty_day_gives_zeros_and_empty_cards(
    client_as: ClientAs, staff: dict[Role, User]
) -> None:
    body = await home(client_as, staff[Role.SUPER_ADMIN])

    assert body["date"] == "2026-12-11"
    assert body["server_time"] == NOW
    assert body["ids_waiting"] == {"count": 0, "oldest_waiting_since": None}
    assert body["starting_soon"] is None
    assert body["upcoming_blocks"] == {"count_next_7_days": 0, "items": []}
    assert set(body["today"].values()) == {0}


# --- ids_waiting ----------------------------------------------------------------------------


async def test_ids_waiting_counts_only_pending_students_with_both_photos(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    await make_student(db_session, status=VerificationStatus.PENDING, id_card_uploaded_at=at(9))
    # Still on onboarding step 1: signed in, no photos.
    await make_student(db_session, status=VerificationStatus.PENDING, with_id_card=False)
    # Photos deleted by a Super admin: back to PENDING without photos, not waiting.
    await make_student(
        db_session,
        status=VerificationStatus.PENDING,
        id_card_front_path=None,
        id_card_back_path=None,
        id_card_uploaded_at=None,
    )
    for status in (
        VerificationStatus.APPROVED,
        VerificationStatus.REVOKED,
        VerificationStatus.EXPIRED,
    ):
        await make_student(db_session, status=status, id_card_uploaded_at=at(8))

    body = await home(client_as, staff[Role.SUPER_ADMIN])

    assert body["ids_waiting"] == {"count": 1, "oldest_waiting_since": iso(9)}


# --- starting_soon --------------------------------------------------------------------------


async def test_starting_soon_before_opening_is_the_first_slots_of_the_day(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User], clock: FrozenClock
) -> None:
    sport = await make_sport(db_session, name="Badminton")
    court_1 = await make_venue(db_session, sport, name="Court 1", capacity=4)
    court_2 = await make_venue(db_session, sport, name="Court 2", capacity=1)
    await make_booking(db_session, await make_student(db_session), court_2, at(8))
    clock.move_to("2026-12-11T07:00:00+05:30")

    soon = (await home(client_as, staff[Role.VIEW_ONLY]))["starting_soon"]

    assert soon["start"] == iso(8)
    assert [
        (s["venue_id"], s["end"], s["booked_count"], s["spots_left"]) for s in soon["slots"]
    ] == [
        (court_1.id, iso(9), 0, 4),
        (court_2.id, iso(9), 1, 0),
    ]
    assert (soon["games"], soon["players"], soon["spots_free"]) == (1, 1, 4)


async def test_starting_soon_is_null_after_the_short_last_slot_has_started(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User], clock: FrozenClock
) -> None:
    """Opening 08:10: eleven full slots and a short last slot 19:10-20:00."""
    await make_settings(db_session, opening_time=time(8, 10))
    court = await make_venue(db_session, await make_sport(db_session), capacity=2)
    viewer = staff[Role.VIEW_ONLY]

    clock.move_to("2026-12-11T18:50:00+05:30")
    soon = (await home(client_as, viewer))["starting_soon"]
    assert soon["start"] == iso(19, 10)
    assert [(s["venue_id"], s["end"]) for s in soon["slots"]] == [(court.id, iso(20))]

    clock.move_to("2026-12-11T19:30:00+05:30")
    assert (await home(client_as, viewer))["starting_soon"] is None


async def test_starting_soon_needs_a_start_strictly_after_now(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User], clock: FrozenClock
) -> None:
    await make_venue(db_session, await make_sport(db_session), capacity=1)
    clock.move_to("2026-12-11T16:00:00+05:30")

    assert (await home(client_as, staff[Role.VIEW_ONLY]))["starting_soon"]["start"] == iso(17)


async def test_starting_soon_respects_each_sports_slot_length(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User], clock: FrozenClock
) -> None:
    """90-minute slots start 08:00, 09:30, ..., 15:30, 17:00, 18:30; hourly ones on the hour."""
    hourly = await make_venue(db_session, await make_sport(db_session, name="A"), capacity=1)
    long_sport = await make_sport(db_session, name="B", slot_duration_override=90)
    long = await make_venue(db_session, long_sport, capacity=1)
    viewer = staff[Role.VIEW_ONLY]

    clock.move_to("2026-12-11T15:20:00+05:30")
    soon = (await home(client_as, viewer))["starting_soon"]
    assert soon["start"] == iso(15, 30)
    assert [(s["venue_id"], s["end"]) for s in soon["slots"]] == [(long.id, iso(17))]

    clock.move_to("2026-12-11T16:10:00+05:30")
    soon = (await home(client_as, viewer))["starting_soon"]
    assert soon["start"] == iso(17)
    assert [(s["venue_id"], s["end"]) for s in soon["slots"]] == [
        (hourly.id, iso(18)),
        (long.id, iso(18, 30)),
    ]


async def test_starting_soon_leaves_out_blocked_slots_and_closed_courts(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    sport = await make_sport(db_session, name="Badminton")
    open_court = await make_venue(db_session, sport, name="Court 1", capacity=4)
    blocked = await make_venue(db_session, sport, name="Court 2", capacity=4)
    await make_venue(db_session, sport, name="Court 3", is_active=False)
    closed_sport = await make_sport(db_session, name="Hockey", is_active=False)
    await make_venue(db_session, closed_sport, name="Ground")
    await make_block(db_session, blocked, at(16), at(17))

    soon = (await home(client_as, staff[Role.VIEW_ONLY]))["starting_soon"]

    assert soon["start"] == iso(16)
    assert [s["venue_id"] for s in soon["slots"]] == [open_court.id]
    assert (soon["games"], soon["players"], soon["spots_free"]) == (0, 0, 4)


# --- today ----------------------------------------------------------------------------------


async def test_a_no_show_lowers_players_on_court_and_raises_no_shows(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User], clock: FrozenClock
) -> None:
    court = await make_venue(db_session, await make_sport(db_session), capacity=4)
    bookings = [
        await make_booking(db_session, await make_student(db_session), court, at(16))
        for _ in range(3)
    ]
    clock.move_to("2026-12-11T16:15:00+05:30")
    viewer = staff[Role.VIEW_ONLY]
    before = (await home(client_as, viewer))["today"]

    no_show: Booking = bookings[0]
    no_show.status = NO_SHOW
    no_show.no_show_at = now_utc()
    await db_session.flush()
    after = (await home(client_as, viewer))["today"]

    assert (before["players_on_court_now"], after["players_on_court_now"]) == (3, 2)
    assert (before["no_shows_today"], after["no_shows_today"]) == (0, 1)
    assert (before["courts_in_use_now"], after["courts_in_use_now"]) == (1, 1)
    # A no-show still used the student's booking (and quota) for today.
    assert before["bookings_today"] == after["bookings_today"] == 3
    # Its spot is free again: 45 minutes are left, more than the walk-in cutoff.
    assert after["spots_free_today"] == before["spots_free_today"] + 1


async def test_players_on_court_counts_from_the_start_and_not_at_the_end(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User], clock: FrozenClock
) -> None:
    court = await make_venue(db_session, await make_sport(db_session), capacity=1)
    await make_booking(db_session, await make_student(db_session), court, at(16))
    viewer = staff[Role.VIEW_ONLY]

    for moment, playing in (("15:59:59", 0), ("16:00:00", 1), ("16:59:59", 1), ("17:00:00", 0)):
        clock.move_to(f"2026-12-11T{moment}+05:30")
        today = (await home(client_as, viewer))["today"]
        assert (today["players_on_court_now"], today["courts_in_use_now"]) == (playing, playing)


async def test_access_ending_soon_follows_expiry_reminder_days(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    for last_day in (date(2026, 12, 11), date(2026, 12, 12), date(2026, 12, 18)):
        await make_student(db_session, verified_until=last_day)
    viewer = staff[Role.VIEW_ONLY]

    for days, expected in ((0, 1), (1, 2), (6, 2), (7, 3)):
        await make_settings(db_session, expiry_reminder_days=days)
        assert (await home(client_as, viewer))["today"]["access_ending_soon"] == expected

    # A huge setting never overflows the date range.
    await make_settings(db_session, expiry_reminder_days=10**8)
    assert (await home(client_as, viewer))["today"]["access_ending_soon"] == 3


# --- upcoming_blocks ------------------------------------------------------------------------


async def test_upcoming_blocks_window_grouping_and_limit(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    sport = await make_sport(db_session, name="Badminton")
    court_1, court_2, court_3 = [
        await make_venue(db_session, sport, name=f"Court {n}") for n in (1, 2, 3)
    ]
    closed = await make_venue(db_session, sport, name="Court 9", is_active=False)
    series = uuid.uuid4()
    # Ended exactly now: over.
    await make_block(db_session, court_3, at(14, 50), at(15, 50), reason="Over")
    # In progress: shown first.
    running = await make_block(db_session, court_1, at(15), at(16), reason="Running")
    # One block saved on two courts as a series, and a block at the same time for another reason.
    saturday = [
        await make_block(
            db_session,
            court,
            at(10, day=12),
            at(11, day=12),
            reason="Practice",
            recurrence_group_id=series,
        )
        for court in (court_2, court_1)
    ]
    other_reason = await make_block(
        db_session, court_3, at(10, day=12), at(11, day=12), reason="WSP"
    )
    await make_block(db_session, court_1, at(9, day=14), at(10, day=14), reason="Camp")
    # A closed court's block is still a block.
    await make_block(db_session, closed, at(12, day=15), at(13, day=15), reason="Closed court")
    # Starts one minute before now + 7 days: counted; exactly at now + 7 days: not.
    await make_block(db_session, court_2, at(15, 49, day=18), at(16, 49, day=18), reason="Edge")
    await make_block(db_session, court_3, at(15, 50, day=18), at(16, 50, day=18), reason="Out")

    blocks = (await home(client_as, staff[Role.SUPER_ADMIN]))["upcoming_blocks"]

    # Running, Practice, WSP, Camp, Closed court, Edge; only the first three are shown.
    assert blocks["count_next_7_days"] == 6
    assert [
        (item["block_ids"], item["reason"], item["venue_names"], item["recurrence_group_id"])
        for item in blocks["items"]
    ] == [
        ([str(running.id)], "Running", ["Badminton · Court 1"], None),
        (
            # The rows of one item are ordered by sport, then court name.
            [str(saturday[1].id), str(saturday[0].id)],
            "Practice",
            ["Badminton · Court 1", "Badminton · Court 2"],
            str(series),
        ),
        ([str(other_reason.id)], "WSP", ["Badminton · Court 3"], None),
    ]
    assert (blocks["items"][0]["block_date"], blocks["items"][1]["block_date"]) == (
        "2026-12-11",
        "2026-12-12",
    )
    assert (blocks["items"][1]["start"], blocks["items"][1]["end"]) == (
        iso(10, day=12),
        iso(11, day=12),
    )
    assert all(item["students_notified"] == 0 for item in blocks["items"])


async def test_mixed_series_rows_share_no_recurrence_group_id(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    sport = await make_sport(db_session, name="Badminton")
    courts = [await make_venue(db_session, sport, name=f"Court {n}") for n in (1, 2)]
    for court in courts:
        await make_block(
            db_session,
            court,
            at(9, day=14),
            at(10, day=14),
            reason="Camp",
            recurrence_group_id=uuid.uuid4(),
        )

    items = (await home(client_as, staff[Role.SUPER_ADMIN]))["upcoming_blocks"]["items"]

    assert len(items) == 1
    assert items[0]["recurrence_group_id"] is None
    assert items[0]["venue_names"] == ["Badminton · Court 1", "Badminton · Court 2"]


async def test_students_notified_counts_the_students_the_block_cancelled(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    """Block preemption stores the block's reason on each booking it cancels (database.md)."""
    sport = await make_sport(db_session, name="Badminton")
    court_1, court_2, court_3 = [
        await make_venue(db_session, sport, name=f"Court {n}") for n in (1, 2, 3)
    ]
    reason = "Inter-college practice"
    for court in (court_1, court_2):
        await make_block(db_session, court, at(17), at(19), reason=reason)
    ana, ben, cai, dev, eli = [await make_student(db_session) for _ in range(5)]

    async def cancelled(
        student: User, court: Venue, start: datetime, status: BookingStatus, why: str | None
    ) -> None:
        await make_booking(
            db_session, student, court, start, status=status, cancellation_reason=why
        )

    # Told: one student on both courts of the block counts once; another in a later slot.
    await cancelled(ana, court_1, at(17), CANCELLED_BY_ADMIN, reason)
    await cancelled(ana, court_2, at(18), CANCELLED_BY_ADMIN, reason)
    await cancelled(ben, court_2, at(18), CANCELLED_BY_ADMIN, reason)
    # Not told by this block: another reason, a self-cancel, another court, before the block.
    await cancelled(cai, court_1, at(17), CANCELLED_BY_ADMIN, "Repairs")
    await cancelled(dev, court_1, at(18), CANCELLED_BY_USER, reason)
    await cancelled(eli, court_3, at(17), CANCELLED_BY_ADMIN, reason)
    await cancelled(eli, court_1, at(16), CANCELLED_BY_ADMIN, reason)

    items = (await home(client_as, staff[Role.SUPER_ADMIN]))["upcoming_blocks"]["items"]

    assert [(item["reason"], item["students_notified"]) for item in items] == [(reason, 2)]


# --- Queries --------------------------------------------------------------------------------


async def test_query_count_does_not_grow_with_courts_bookings_or_blocks(
    db_session: AsyncSession, client_as: ClientAs, staff: dict[Role, User]
) -> None:
    await make_student(db_session, status=VerificationStatus.PENDING)
    sport = await make_sport(db_session)
    first = await make_venue(db_session, sport, capacity=4)
    await make_block(db_session, first, at(18), at(19))
    caller = client_as(staff[Role.SUPER_ADMIN])
    statements: list[str] = []

    def count(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    assert db_session.bind is not None
    raw = db_session.bind.sync_connection  # type: ignore[union-attr]
    event.listen(raw, "before_cursor_execute", count)
    try:
        await home_as(caller)
        small = len(statements)
        for n in range(5):
            venue = await make_venue(db_session, sport, capacity=4)
            await make_block(db_session, venue, at(8, day=12 + n), at(9, day=12 + n))
            for hour in (10, 15, 16):
                for _ in range(2):
                    await make_booking(db_session, await make_student(db_session), venue, at(hour))
        statements.clear()
        body = await home_as(caller)
        large = len(statements)
    finally:
        event.remove(raw, "before_cursor_execute", count)

    assert body["today"]["courts_active"] == 6
    assert body["upcoming_blocks"]["count_next_7_days"] == 6
    assert large == small
    assert large <= 12
