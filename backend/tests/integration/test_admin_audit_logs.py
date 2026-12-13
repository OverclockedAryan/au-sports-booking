"""Integration tests for ``GET /api/v1/admin/audit-logs``, the Activity log (#71)."""

import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, User
from app.models.enums import AuditAction, AuditTarget, Role, VerificationStatus
from app.services.activity_log import REDACTED
from tests.conftest import ClientAs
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
from tests.unit.test_audit_summaries import FIXTURES

pytestmark = pytest.mark.db

PATH = "/api/v1/admin/audit-logs"
# 4:00 PM IST on 11 Dec 2026.
BASE = datetime(2026, 12, 11, 10, 30, tzinfo=UTC)


async def _log(
    db: AsyncSession,
    *,
    action: str = AuditAction.SPORT_CREATED,
    target_type: str = AuditTarget.SPORT,
    target_id: object = 1,
    actor: User | None = None,
    details: dict[str, Any] | None = None,
    at: datetime = BASE,
) -> AuditLog:
    """An audit row with a chosen ``created_at`` (tests only: app code uses ``record_audit``)."""
    row = AuditLog(
        actor_id=actor.id if actor is not None else None,
        action_type=str(action),
        target_type=str(target_type),
        target_id=str(target_id),
        details=details if details is not None else {},
        created_at=at,
    )
    db.add(row)
    await db.flush()
    return row


async def _get(client: httpx.AsyncClient, **params: object) -> httpx.Response:
    return await client.get(PATH, params={k: str(v) for k, v in params.items()})


def _ids(response: httpx.Response) -> list[str]:
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


@pytest.fixture
async def admin(db_session: AsyncSession) -> User:
    return await make_staff(
        db_session, role=Role.SUPER_ADMIN, full_name="Sonia Mehta", email="sonia.m@ahduni.edu.in"
    )


# --- Shape, order and access -----------------------------------------------------------------


async def test_super_admin_gets_every_field_newest_first(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    ravi = await make_staff(
        db_session,
        role=Role.RECEPTION_ADMIN,
        full_name="Ravi Kumar",
        email="ravi.k@ahduni.edu.in",
    )
    riya = await make_student(db_session, full_name="Riya Shah")
    badminton = await make_sport(db_session, name="Badminton")
    court = await make_venue(db_session, badminton, name="Badminton Court 1")
    booking = await make_booking(db_session, riya, court, BASE)
    older = await _log(
        db_session, actor=admin, target_id=badminton.id, at=BASE - timedelta(hours=1)
    )
    newest = await _log(
        db_session,
        actor=ravi,
        action=AuditAction.BOOKING_NO_SHOW,
        target_type=AuditTarget.BOOKING,
        target_id=booking.id,
        details={"before": {"status": "CONFIRMED"}, "after": {"status": "NO_SHOW"}},
        at=BASE + timedelta(minutes=12),
    )

    response = await _get(client_as(admin))

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert (body["total"], body["page"], body["page_size"]) == (2, 1, 25)
    assert [item["id"] for item in body["items"]] == [str(newest.id), str(older.id)]
    assert body["items"][0] == {
        "id": str(newest.id),
        "actor_id": str(ravi.id),
        "actor_name": "Ravi Kumar",
        "actor_email": "ravi.k@ahduni.edu.in",
        "actor_role": "reception_admin",
        "action_type": "BOOKING_NO_SHOW",
        "target_type": "booking",
        "target_id": str(booking.id),
        "target_label": "Riya Shah · Badminton Court 1 · 11 Dec, 4:00 PM",
        "summary": "Ravi Kumar marked Riya Shah as no-show (Badminton Court 1, 11 Dec, 4:00 PM)",
        "details": {"before": {"status": "CONFIRMED"}, "after": {"status": "NO_SHOW"}},
        "created_at": "2026-12-11T16:12:00+05:30",
    }
    assert body["items"][1]["summary"] == "Sonia Mehta added the sport Badminton"


async def test_rows_at_the_same_moment_have_a_stable_order(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    rows = [await _log(db_session, actor=admin, target_id=n) for n in range(1, 6)]

    response = await _get(client_as(admin))

    assert _ids(response) == sorted((str(row.id) for row in rows), reverse=True)


@pytest.mark.parametrize(
    ("role", "status", "error_code"),
    [
        (Role.RECEPTION_ADMIN, 403, "FORBIDDEN_ROLE"),
        (Role.VIEW_ONLY, 403, "FORBIDDEN_ROLE"),
        (Role.STUDENT, 403, "FORBIDDEN"),
    ],
)
async def test_only_super_admins_may_read_the_log(
    db_session: AsyncSession, client_as: ClientAs, role: Role, status: int, error_code: str
) -> None:
    if role == Role.STUDENT:
        user = await make_student(db_session)
    else:
        user = await make_staff(db_session, role=role)
    await _log(db_session, actor=await make_staff(db_session))

    response = await _get(client_as(user))

    assert response.status_code == status
    assert response.json()["error_code"] == error_code


async def test_signed_out_is_401(client: httpx.AsyncClient) -> None:
    response = await client.get(PATH)

    assert response.status_code == 401
    assert response.json()["error_code"] == "UNAUTHENTICATED"


# --- Filters ---------------------------------------------------------------------------------


async def test_filter_by_actor_and_action(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    ravi = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    mine = await _log(db_session, actor=admin, action=AuditAction.SPORT_CREATED)
    await _log(db_session, actor=admin, action=AuditAction.SPORT_UPDATED)
    theirs = await _log(db_session, actor=ravi, action=AuditAction.SPORT_CREATED)
    client = client_as(admin)

    assert _ids(await _get(client, actor_id=ravi.id)) == [str(theirs.id)]
    by_action = await _get(client, action_type="SPORT_CREATED")
    assert sorted(_ids(by_action)) == sorted([str(mine.id), str(theirs.id)])
    both = await _get(client, actor_id=admin.id, action_type="SPORT_CREATED")
    assert _ids(both) == [str(mine.id)]
    assert both.json()["total"] == 1


async def test_filter_by_target(db_session: AsyncSession, client_as: ClientAs, admin: User) -> None:
    venue_row = await _log(db_session, actor=admin, target_type=AuditTarget.VENUE, target_id=7)
    sport_row = await _log(db_session, actor=admin, target_type=AuditTarget.SPORT, target_id=7)
    await _log(db_session, actor=admin, target_type=AuditTarget.SPORT, target_id=8)
    client = client_as(admin)

    assert _ids(await _get(client, target_type="venue", target_id=7)) == [str(venue_row.id)]
    by_type = await _get(client, target_type="sport")
    assert len(_ids(by_type)) == 2
    by_id = await _get(client, target_id=7)
    assert sorted(_ids(by_id)) == sorted([str(venue_row.id), str(sport_row.id)])


async def test_date_range_is_whole_ist_days_inclusive(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    def ist(text: str) -> datetime:
        return datetime.fromisoformat(f"{text}+05:30")

    before = await _log(db_session, actor=admin, at=ist("2026-12-10T23:59:59"))
    first = await _log(db_session, actor=admin, at=ist("2026-12-11T00:00:00"))
    last = await _log(db_session, actor=admin, at=ist("2026-12-11T23:59:59.999"))
    after = await _log(db_session, actor=admin, at=ist("2026-12-12T00:00:00"))
    client = client_as(admin)

    one_day = await _get(client, from_date="2026-12-11", to_date="2026-12-11")
    assert _ids(one_day) == [str(last.id), str(first.id)]
    assert _ids(await _get(client, from_date="2026-12-12")) == [str(after.id)]
    assert _ids(await _get(client, to_date="2026-12-10")) == [str(before.id)]
    assert len(_ids(await _get(client, to_date="9999-12-31"))) == 4
    assert len(_ids(await _get(client))) == 4


async def test_q_matches_actor_and_current_target_names(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    ravi = await make_staff(
        db_session, role=Role.RECEPTION_ADMIN, full_name="Ravi Kumar", email="ravi.k@ahduni.edu.in"
    )
    riya = await make_student(db_session, full_name="Riya Shah", email="riya.s@ahduni.edu.in")
    aarav = await make_student(db_session, full_name="Aarav Patel")
    tt = await make_sport(db_session, name="Table Tennis")
    table = await make_venue(db_session, tt, name="Table 1")
    programme = await make_program(db_session, name="Integrated MBA")
    booking = await make_booking(db_session, aarav, table, BASE)
    block = await make_block(
        db_session,
        table,
        BASE + timedelta(days=1),
        BASE + timedelta(days=1, hours=1),
        created_by=admin,
    )
    group = uuid.uuid4()
    await make_block(
        db_session,
        table,
        BASE + timedelta(days=2),
        BASE + timedelta(days=2, hours=1),
        created_by=admin,
        recurrence_group_id=group,
    )

    by_ravi = await _log(db_session, actor=ravi, target_id=999)
    about_riya = await _log(
        db_session,
        actor=admin,
        action=AuditAction.ID_APPROVED,
        target_type="user",
        target_id=riya.id,
    )
    about_booking = await _log(
        db_session,
        actor=admin,
        action=AuditAction.BOOKING_NO_SHOW,
        target_type="booking",
        target_id=booking.id,
    )
    about_table = await _log(
        db_session,
        actor=admin,
        action=AuditAction.VENUE_UPDATED,
        target_type="venue",
        target_id=table.id,
    )
    about_tt = await _log(db_session, actor=admin, target_type="sport", target_id=tt.id)
    about_programme = await _log(
        db_session,
        actor=admin,
        action=AuditAction.PROGRAM_CREATED,
        target_type="program",
        target_id=programme.id,
    )
    about_block = await _log(
        db_session,
        actor=admin,
        action=AuditAction.BLOCK_CREATED,
        target_type="admin_block",
        target_id=block.id,
    )
    about_series = await _log(
        db_session,
        actor=admin,
        action=AuditAction.BLOCK_CREATED,
        target_type="block_series",
        target_id=group,
    )
    about_settings = await _log(
        db_session,
        actor=admin,
        action=AuditAction.SETTINGS_UPDATED,
        target_type="system_settings",
        target_id=1,
    )
    deleted_block_id = uuid.uuid4()
    about_deleted_block = await _log(
        db_session,
        actor=admin,
        action=AuditAction.BLOCK_CREATED,
        target_type="admin_block",
        target_id=deleted_block_id,
    )
    stored = await _log(
        db_session,
        actor=admin,
        action=AuditAction.BLOCK_DELETED,
        target_type="admin_block",
        target_id=deleted_block_id,
        details={"target_label": "Squash Court 9 · 1 Jan, 8:00 AM to 9:00 AM"},
    )
    client = client_as(admin)

    async def found(q: str) -> set[str]:
        return set(_ids(await _get(client, q=q)))

    assert await found("ravi kumar") == {str(by_ravi.id)}
    assert await found("RAVI.K@") == {str(by_ravi.id)}
    assert await found("riya") == {str(about_riya.id)}
    assert await found("riya.s@ahduni") == {str(about_riya.id)}
    assert await found("Aarav") == {str(about_booking.id)}
    table_rows = {about_table.id, about_tt.id, about_block.id, about_series.id}
    assert await found("table tennis") == {str(row_id) for row_id in table_rows}
    assert await found("Table 1") == {
        str(about_table.id),
        str(about_block.id),
        str(about_series.id),
    }
    assert await found("integrated") == {str(about_programme.id)}
    assert await found("booking rules") == {str(about_settings.id)}
    assert await found("squash") == {str(about_deleted_block.id), str(stored.id)}
    assert await found("sonia") == {
        str(row.id)
        for row in (
            about_riya,
            about_booking,
            about_table,
            about_tt,
            about_programme,
            about_block,
            about_series,
            about_settings,
            about_deleted_block,
            stored,
        )
    }
    assert await found("nobody-at-all") == set()


async def test_q_is_trimmed_and_matched_literally(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    other = await make_staff(db_session, full_name="Ann_Lee 100%")
    row = await _log(db_session, actor=other)
    await _log(db_session, actor=await make_staff(db_session, full_name="AnnXLee 1000"))
    client = client_as(admin)

    assert _ids(await _get(client, q="  n_l ")) == [str(row.id)]
    assert _ids(await _get(client, q=f"  n_l {' ' * 100}")) == [str(row.id)]
    assert _ids(await _get(client, q="0%")) == [str(row.id)]
    assert _ids(await _get(client, q="%%")) == []


async def test_pagination_totals(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    rows = [
        await _log(db_session, actor=admin, target_id=n, at=BASE + timedelta(minutes=n))
        for n in range(30)
    ]
    newest_first = [str(row.id) for row in reversed(rows)]
    client = client_as(admin)

    first = await _get(client)
    second = await _get(client, page=2)
    small = await _get(client, page=3, page_size=7)
    beyond = await _get(client, page=4)

    assert first.json()["total"] == 30
    assert _ids(first) == newest_first[:25]
    assert _ids(second) == newest_first[25:]
    assert (second.json()["page"], second.json()["page_size"]) == (2, 25)
    assert _ids(small) == newest_first[14:21]
    assert (beyond.json()["items"], beyond.json()["total"]) == ([], 30)
    assert len(_ids(await _get(client, page_size=100))) == 30


@pytest.mark.parametrize(
    "params",
    [
        {"action_type": "NOT_AN_ACTION"},
        {"action_type": "sport_created"},
        {"target_type": "court"},
        {"actor_id": "not-a-uuid"},
        {"target_id": "x" * 65},
        {"from_date": "11-12-2026"},
        {"from_date": "2026-12-12", "to_date": "2026-12-11"},
        {"q": "a"},
        {"q": "  a  "},
        {"q": "x" * 101},
        {"page": 0},
        {"page_size": 0},
        {"page_size": 101},
    ],
)
async def test_invalid_queries_are_422(
    client_as: ClientAs, admin: User, params: dict[str, object]
) -> None:
    response = await _get(client_as(admin), **params)

    assert response.status_code == 422
    assert response.json()["error_code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("action", list(AuditAction), ids=str)
async def test_every_known_action_type_is_accepted_as_a_filter(
    db_session: AsyncSession, client_as: ClientAs, admin: User, action: AuditAction
) -> None:
    row = await _log(db_session, actor=admin, action=action)

    assert _ids(await _get(client_as(admin), action_type=action.value)) == [str(row.id)]


# --- Labels and summaries --------------------------------------------------------------------


async def test_labels_come_from_the_live_rows(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    riya = await make_student(db_session, full_name="Riya Shah")
    invite = await make_staff(
        db_session, role=Role.VIEW_ONLY, signed_in=False, email="kunal.shah@ahduni.edu.in"
    )
    badminton = await make_sport(db_session, name="Badminton")
    court = await make_venue(db_session, badminton, name="Badminton Court 1")
    other = await make_venue(db_session, badminton, name="Badminton Court 2")
    tt = await make_sport(db_session, name="Table Tennis")
    table = await make_venue(db_session, tt, name="Table 1")
    programme = await make_program(db_session, name="BTech")
    booking = await make_booking(db_session, riya, court, BASE)
    # 8:00 AM to 12:00 PM IST on 12 Dec.
    block_start = datetime(2026, 12, 12, 2, 30, tzinfo=UTC)
    block = await make_block(
        db_session, court, block_start, block_start + timedelta(hours=4), created_by=admin
    )
    group = uuid.uuid4()
    for venue, day in ((court, 15), (other, 15), (court, 17)):
        start = datetime(2026, 12, day, 10, 30, tzinfo=UTC)
        await make_block(
            db_session,
            venue,
            start,
            start + timedelta(hours=1),
            created_by=admin,
            recurrence_group_id=group,
        )
    missing = uuid.uuid4()
    targets: list[tuple[str, object, str]] = [
        ("user", riya.id, "Riya Shah"),
        ("user", invite.id, "kunal.shah@ahduni.edu.in"),
        ("booking", booking.id, "Riya Shah · Badminton Court 1 · 11 Dec, 4:00 PM"),
        ("venue", court.id, "Badminton Court 1"),
        ("venue", table.id, "Table Tennis · Table 1"),
        ("sport", badminton.id, "Badminton"),
        ("program", programme.id, "BTech"),
        ("admin_block", block.id, "Badminton Court 1 · 12 Dec, 8:00 AM to 12:00 PM"),
        ("block_series", group, "2 courts · 15 Dec to 17 Dec (repeating)"),
        ("system_settings", 1, "Booking rules"),
        ("booking", missing, f"booking {missing}"),
        ("venue", "abc", "venue abc"),
        ("venue", "99999999999", "venue 99999999999"),
        ("user", "not-a-uuid", "user not-a-uuid"),
        ("court_v2", "5", "court_v2 5"),
    ]
    for minute, (target_type, target_id, _) in enumerate(targets):
        await _log(
            db_session,
            actor=admin,
            action="SOMETHING_NEW",
            target_type=target_type,
            target_id=target_id,
            at=BASE - timedelta(minutes=minute),
        )

    response = await _get(client_as(admin), page_size=100)

    assert [item["target_label"] for item in response.json()["items"]] == [
        label for _, _, label in targets
    ]


async def test_a_stored_label_wins_over_the_live_row(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    sport = await make_sport(db_session, name="Squash")
    await _log(
        db_session,
        actor=admin,
        action=AuditAction.SPORT_UPDATED,
        target_id=sport.id,
        details={"target_label": "Old squash", "after": {"is_active": False}},
    )

    item = (await _get(client_as(admin))).json()["items"][0]

    assert item["target_label"] == "Old squash"
    assert item["summary"] == "Sonia Mehta closed Old squash"


async def _target_for(
    db: AsyncSession, target_type: AuditTarget, admin: User
) -> tuple[object, str]:
    """A live target of ``target_type`` and the name the summary must contain."""
    match target_type:
        case AuditTarget.USER:
            user = await make_student(db, full_name="Riya Shah")
            return user.id, "Riya Shah"
        case AuditTarget.BOOKING:
            student = await make_student(db, full_name="Riya Shah")
            venue = await make_venue(db, await make_sport(db, name="Badminton"), name="Court 1")
            booking = await make_booking(db, student, venue, BASE)
            return booking.id, "Riya Shah"
        case AuditTarget.ADMIN_BLOCK:
            venue = await make_venue(db, await make_sport(db, name="Badminton"), name="Court 1")
            block = await make_block(db, venue, BASE, BASE + timedelta(hours=1), created_by=admin)
            return block.id, "Badminton · Court 1"
        case AuditTarget.SYSTEM_SETTINGS:
            return 1, "booking rules"
        case AuditTarget.SPORT:
            sport = await make_sport(db, name="Badminton")
            return sport.id, "Badminton"
        case AuditTarget.VENUE:
            venue = await make_venue(db, await make_sport(db, name="Badminton"), name="Court 1")
            return venue.id, "Badminton · Court 1"
        case AuditTarget.PROGRAM:
            programme = await make_program(db, name="BTech")
            return programme.id, "BTech"
        case _:
            raise AssertionError(target_type)


@pytest.mark.parametrize("action", list(AuditAction), ids=str)
async def test_every_action_type_renders_a_summary(
    db_session: AsyncSession, client_as: ClientAs, admin: User, action: AuditAction
) -> None:
    target_type, _, details = FIXTURES[action]
    target_id, name = await _target_for(db_session, target_type, admin)
    await _log(
        db_session,
        actor=admin,
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=details,
    )

    item = (await _get(client_as(admin))).json()["items"][0]

    assert item["summary"].strip()
    assert " did " not in item["summary"]
    assert name.casefold() in item["summary"].casefold()


async def test_an_unknown_action_uses_the_generic_sentence(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    await _log(db_session, actor=admin, action="COURT_PAINTED", target_type="venue", target_id=7)

    item = (await _get(client_as(admin))).json()["items"][0]

    assert item["summary"] == "Sonia Mehta did COURT_PAINTED on venue 7"
    assert item["action_type"] == "COURT_PAINTED"


async def test_a_system_action_has_no_actor(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    await _log(
        db_session,
        action=AuditAction.SUPER_ADMIN_GRANTED_CLI,
        target_type="user",
        target_id=admin.id,
        details={"after": {"role": "super_admin"}, "source": "cli"},
    )

    item = (await _get(client_as(admin))).json()["items"][0]

    assert (item["actor_id"], item["actor_name"], item["actor_email"], item["actor_role"]) == (
        None,
        None,
        None,
        None,
    )
    assert item["summary"] == "Sonia Mehta was made a Super admin from the command line"
    by_actor = await _get(client_as(admin), actor_id=admin.id)
    assert by_actor.json()["total"] == 0


async def test_actor_fields_are_the_actors_current_profile(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    invited = await make_staff(
        db_session, role=Role.VIEW_ONLY, signed_in=False, email="new.staff@ahduni.edu.in"
    )
    former = await make_staff(db_session, role=Role.RECEPTION_ADMIN, full_name="Pooja Desai")
    await _log(db_session, actor=invited, at=BASE)
    await _log(db_session, actor=former, at=BASE - timedelta(minutes=1))
    former.role = Role.STUDENT
    former.verification_status = VerificationStatus.PENDING
    await db_session.flush()

    items = (await _get(client_as(admin))).json()["items"]

    assert (items[0]["actor_name"], items[0]["actor_role"]) == (None, "view_only")
    assert items[0]["summary"].startswith("new.staff@ahduni.edu.in added the sport")
    assert (items[1]["actor_name"], items[1]["actor_role"]) == ("Pooja Desai", "student")


async def test_secrets_and_photo_paths_in_old_rows_are_masked(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    path = "3f/3f9c0a1b2c3d4e5f60718293a4b5c6d7.webp"
    await _log(
        db_session,
        actor=admin,
        action=AuditAction.ID_PHOTOS_DELETED,
        target_type="user",
        target_id=admin.id,
        details={
            "before": {"id_card_front_path": path, "photos": "present"},
            "after": {"photos": "deleted", "files": [path]},
            "session_token": "abc",
        },
    )

    item = (await _get(client_as(admin))).json()["items"][0]

    assert item["details"] == {
        "before": {"id_card_front_path": REDACTED, "photos": "present"},
        "after": {"photos": "deleted", "files": [REDACTED]},
        "session_token": REDACTED,
    }
    assert path not in str(item)


async def test_search_text_and_details_never_reach_the_app_logs(
    db_session: AsyncSession,
    client_as: ClientAs,
    admin: User,
    caplog: pytest.LogCaptureFixture,
) -> None:
    riya = await make_student(db_session, full_name="Riya Shah")
    await _log(
        db_session,
        actor=admin,
        action=AuditAction.ID_REJECTED,
        target_type="user",
        target_id=riya.id,
        details={"reason_code": "OTHER", "reason": "Wrong card uploaded"},
    )

    with caplog.at_level(logging.DEBUG):
        response = await _get(client_as(admin), q="Riya Shah")

    assert response.status_code == 200
    app_records = [record for record in caplog.records if record.name.startswith("app")]
    assert any(record.name == "app.access" for record in app_records)
    logged = " ".join(f"{record.getMessage()} {record.__dict__}" for record in app_records)
    assert "Riya" not in logged
    assert "Wrong card" not in logged


# --- Written by the real services ------------------------------------------------------------


async def test_staff_changes_appear_with_summaries(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    client = client_as(admin)
    added = await client.post(
        "/api/v1/admin/staff", json={"email": "kunal.shah@ahduni.edu.in", "role": "view_only"}
    )
    assert added.status_code == 201, added.text
    staff_id = added.json()["id"]
    changed = await client.patch(
        f"/api/v1/admin/staff/{staff_id}", json={"role": "reception_admin"}
    )
    assert changed.status_code == 200, changed.text
    removed = await client.delete(f"/api/v1/admin/staff/{staff_id}")
    assert removed.status_code == 204, removed.text

    response = await _get(client, target_id=staff_id)

    summaries = [item["summary"] for item in response.json()["items"]]
    # Same transaction in tests, so created_at can tie: compare as a set.
    assert set(summaries) == {
        "Sonia Mehta added kunal.shah@ahduni.edu.in to staff as View only",
        "Sonia Mehta changed kunal.shah@ahduni.edu.in's role from View only to Reception admin",
        "Sonia Mehta removed kunal.shah@ahduni.edu.in from staff (was Reception admin) and "
        "deleted the unused invitation",
    }
    labels = {item["target_label"] for item in response.json()["items"]}
    assert labels == {"kunal.shah@ahduni.edu.in"}


async def test_id_checks_appear_with_summaries_and_no_copied_names(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    ravi = await make_staff(
        db_session, role=Role.RECEPTION_ADMIN, full_name="Ravi Kumar", email="ravi.k@ahduni.edu.in"
    )
    riya = await make_student(db_session, full_name="Riya Shah", status=VerificationStatus.PENDING)
    aarav = await make_student(
        db_session, full_name="Aarav Patel", status=VerificationStatus.PENDING
    )
    reception = client_as(ravi)
    approved = await reception.patch(
        f"/api/v1/admin/users/{riya.id}/status",
        json={"status": "APPROVED", "expected_status": "PENDING"},
    )
    assert approved.status_code == 200, approved.text
    rejected = await reception.patch(
        f"/api/v1/admin/users/{aarav.id}/status",
        json={"status": "REVOKED", "reason_code": "PHOTO_UNCLEAR", "expected_status": "PENDING"},
    )
    assert rejected.status_code == 200, rejected.text
    until = date.fromisoformat(approved.json()["verified_until"])

    response = await _get(client_as(admin), actor_id=ravi.id)

    items = {item["target_id"]: item for item in response.json()["items"]}
    assert items[str(riya.id)]["summary"] == (
        f"Ravi Kumar approved Riya Shah's ID (can book until {until.day} "
        f"{until.strftime('%b')} {until.year})"
    )
    assert (
        items[str(aarav.id)]["summary"]
        == "Ravi Kumar rejected Aarav Patel's ID: photo blurry or dark"
    )
    assert {item["actor_role"] for item in items.values()} == {"reception_admin"}
    # Names come from the live rows: the immutable audit rows hold none (Decision 1).
    stored = (await db_session.scalars(select(AuditLog).where(AuditLog.actor_id == ravi.id))).all()
    assert len(stored) == 2
    assert not any("Riya" in str(row.details) or "Aarav" in str(row.details) for row in stored)
    assert not any("target_label" in row.details for row in stored)


# --- Decisions pinned, and product questions ------------------------------------------------


async def test_a_deleted_student_disappears_from_labels_and_search(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    # Decision 1: names are resolved when the log is read, so deleting a student's personal data
    # (ADR-011) also removes their name from every older entry; the immutable row keeps only ids.
    riya = await make_student(db_session, full_name="Riya Shah", email="riya.s@ahduni.edu.in")
    riya_id = riya.id
    await _log(
        db_session,
        actor=admin,
        action=AuditAction.ID_REJECTED,
        target_type="user",
        target_id=riya_id,
        details={"reason_code": "PHOTO_UNCLEAR"},
    )
    client = client_as(admin)
    assert (await _get(client, q="riya")).json()["total"] == 1

    await db_session.delete(riya)
    await db_session.flush()

    item = (await _get(client)).json()["items"][0]
    assert item["target_label"] == f"user {riya_id}"
    assert item["summary"] == f"Sonia Mehta rejected user {riya_id}'s ID: photo blurry or dark"
    assert (await _get(client, q="riya")).json()["total"] == 0


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Product question (Decision 3): actor_role is the actor's current role because audit_logs "
        "does not record the role at the time of the action, so a demoted staff member's past "
        "actions read as done by a 'student'. Showing the role at the time needs it stored on "
        "each row (record_audit) and a decision for the rows already written."
    ),
)
async def test_actor_role_is_the_role_at_the_time_of_the_action(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    former = await make_staff(db_session, role=Role.RECEPTION_ADMIN, full_name="Pooja Desai")
    await _log(db_session, actor=former)
    former.role = Role.STUDENT
    former.verification_status = VerificationStatus.PENDING
    await db_session.flush()

    item = (await _get(client_as(admin))).json()["items"][0]

    assert item["actor_role"] == "reception_admin"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Product/contract question for #90: issue #71 specifies one action_type (the last of "
        "repeated values wins), but the frontend mock handler filters by several repeated "
        "action_type values (a multi-select). Decide which the Activity log UI needs."
    ),
)
async def test_repeated_action_types_filter_by_any_of_them(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    created = await _log(db_session, actor=admin, action=AuditAction.SPORT_CREATED)
    updated = await _log(db_session, actor=admin, action=AuditAction.SPORT_UPDATED)
    await _log(db_session, actor=admin, action=AuditAction.VENUE_CREATED)

    response = await client_as(admin).get(
        PATH, params=[("action_type", "SPORT_CREATED"), ("action_type", "SPORT_UPDATED")]
    )

    assert sorted(_ids(response)) == sorted([str(created.id), str(updated.id)])
