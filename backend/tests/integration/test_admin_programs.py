"""``/api/v1/admin/programs`` (#67): list, add, rename and turn programmes on or off.

Programmes are names only (ADR-012). Super admins only; every change writes one audit row with
before/after; nothing is ever deleted; students on a programme that is turned off keep it.
"""

from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST, today_ist
from app.models import AuditLog, Booking, Program, User
from app.models.enums import AuditAction, BookingStatus, Role, VerificationStatus
from app.repositories import programs as programs_repo
from tests.conftest import ClientAs, FreezeTime
from tests.factories import (
    make_booking,
    make_program,
    make_settings,
    make_staff,
    make_student,
    make_venue,
)

pytestmark = pytest.mark.db

PATH = "/api/v1/admin/programs"
PUBLIC_PATH = "/api/v1/programs"
ITEM_KEYS = {"id", "name", "is_active", "students_count"}


def _url(program: Program | int) -> str:
    return f"{PATH}/{program.id if isinstance(program, Program) else program}"


async def _audits(db: AsyncSession) -> list[AuditLog]:
    stmt = select(AuditLog).order_by(AuditLog.created_at.asc(), AuditLog.id.asc())
    return list((await db.scalars(stmt)).all())


async def _stored(db: AsyncSession, program_id: int) -> tuple[str, bool] | None:
    """The row as stored now (a column query, so no stale ORM state is read)."""
    stmt = select(Program.name, Program.is_active).where(Program.id == program_id)
    row = (await db.execute(stmt)).one_or_none()
    return None if row is None else (row.name, row.is_active)


async def _program_count(db: AsyncSession) -> int:
    return (await db.scalar(select(func.count()).select_from(Program))) or 0


def _assert_error(resp: Any, status: int, code: str) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    body: dict[str, Any] = resp.json()
    assert body["error_code"] == code, body
    return body


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


# --- GET /admin/programs -------------------------------------------------------------------------


async def test_lists_every_programme_by_name_with_student_counts(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    imba = await make_program(db_session, name="IMBA")
    btech = await make_program(db_session, name="BTech")
    closed = await make_program(db_session, name="BArch", is_active=False)
    unused = await make_program(db_session, name="Life Sciences")
    # Every verification status counts; a student still onboarding has no programme yet.
    for status in VerificationStatus:
        await make_student(db_session, status=status, program=btech)
    await make_student(db_session, program=closed)
    await make_student(db_session, program=imba)
    await make_student(db_session, status=VerificationStatus.PENDING, with_id_card=False)
    # A student promoted to staff keeps the column but is not a student any more.
    await make_staff(db_session, role=Role.VIEW_ONLY, program_id=imba.id)

    resp = await client_as(admin).get(PATH)

    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    assert resp.json() == [
        {"id": closed.id, "name": "BArch", "is_active": False, "students_count": 1},
        {"id": btech.id, "name": "BTech", "is_active": True, "students_count": 4},
        {"id": imba.id, "name": "IMBA", "is_active": True, "students_count": 1},
        {"id": unused.id, "name": "Life Sciences", "is_active": True, "students_count": 0},
    ]


async def test_no_programmes_is_an_empty_list(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    resp = await client_as(await make_staff(db_session)).get(PATH)

    assert resp.status_code == 200
    assert resp.json() == []


# --- POST /admin/programs ------------------------------------------------------------------------


async def test_add_programme_trims_the_name_and_writes_one_audit_row(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)

    resp = await client_as(admin).post(PATH, json={"name": "  BDes  "})

    assert resp.status_code == 201, resp.text
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert set(body) == ITEM_KEYS
    assert body == {"id": body["id"], "name": "BDes", "is_active": True, "students_count": 0}
    assert await _stored(db_session, body["id"]) == ("BDes", True)
    [audit] = await _audits(db_session)
    assert audit.action_type == AuditAction.PROGRAM_CREATED
    assert audit.target_type == "program"
    assert audit.target_id == str(body["id"])
    assert audit.actor_id == admin.id
    assert "before" not in audit.details
    assert audit.details["after"] == {"name": "BDes", "is_active": True}
    assert audit.details["request_id"] == resp.headers["X-Request-ID"]


async def test_a_programme_added_switched_off_is_listed_for_staff_but_not_for_onboarding(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    client = client_as(admin)

    created = await client.post(PATH, json={"name": "Old BCom", "is_active": False})

    assert created.status_code == 201, created.text
    assert created.json()["is_active"] is False
    [audit] = await _audits(db_session)
    assert audit.details["after"] == {"name": "Old BCom", "is_active": False}
    assert [p["name"] for p in (await client.get(PATH)).json()] == ["Old BCom"]
    assert (await client.get(PUBLIC_PATH)).json() == []


@pytest.mark.parametrize("name", ["BTech", "btech", "BTECH", "  bTeCh  "])
async def test_a_name_already_used_in_any_case_is_409(
    db_session: AsyncSession, client_as: ClientAs, name: str
) -> None:
    admin = await make_staff(db_session)
    existing = await make_program(db_session, name="BTech", is_active=False)

    resp = await client_as(admin).post(PATH, json={"name": name})

    body = _assert_error(resp, 409, "DUPLICATE_RESOURCE")
    assert body["message"] == 'There is already a programme called "BTech". Pick a different name.'
    assert await _program_count(db_session) == 1
    assert await _stored(db_session, existing.id) == ("BTech", False)
    assert await _audits(db_session) == []


async def test_names_may_be_up_to_80_characters_after_trimming(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    longest = "M" * 80

    resp = await client_as(admin).post(PATH, json={"name": f"   {longest}   "})

    assert resp.status_code == 201, resp.text
    assert resp.json()["name"] == longest


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"name": ""}, "Give the programme a name."),
        ({"name": "    "}, "Give the programme a name."),
        ({"name": "M" * 81}, "Keep the programme name to 80 characters or fewer."),
        ({"name": "B\x00Tech"}, "Write the programme name as plain text."),
    ],
)
async def test_an_invalid_name_is_422_and_saves_nothing(
    db_session: AsyncSession, client_as: ClientAs, body: dict[str, Any], message: str
) -> None:
    admin = await make_staff(db_session)

    resp = await client_as(admin).post(PATH, json=body)

    error = _assert_error(resp, 422, "VALIDATION_ERROR")
    assert [(d["loc"], d["msg"]) for d in error["details"]["errors"]] == [
        (["body", "name"], f"Value error, {message}")
    ]
    assert await _program_count(db_session) == 0
    assert await _audits(db_session) == []


async def test_a_programme_length_is_refused_now_that_programmes_are_names_only(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    resp = await client_as(await make_staff(db_session)).post(
        PATH, json={"name": "BTech", "duration_years": 4}
    )

    _assert_error(resp, 422, "VALIDATION_ERROR")
    assert await _program_count(db_session) == 0


# --- PATCH /admin/programs/{id} -------------------------------------------------------------------


async def test_rename_writes_only_the_changed_name(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="B.Tech")
    await make_student(db_session, program=program)
    await make_student(db_session, program=program)

    resp = await client_as(admin).patch(_url(program), json={"name": " BTech ", "is_active": True})

    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    assert resp.json() == {
        "id": program.id,
        "name": "BTech",
        "is_active": True,
        "students_count": 2,
    }
    assert await _stored(db_session, program.id) == ("BTech", True)
    [audit] = await _audits(db_session)
    assert audit.action_type == AuditAction.PROGRAM_UPDATED
    assert (audit.target_type, audit.target_id) == ("program", str(program.id))
    assert audit.actor_id == admin.id
    assert audit.details["before"] == {"name": "B.Tech"}
    assert audit.details["after"] == {"name": "BTech"}


async def test_changing_only_the_case_of_its_own_name_is_allowed(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="Btech")

    resp = await client_as(admin).patch(_url(program), json={"name": "BTech"})

    assert resp.status_code == 200, resp.text
    assert await _stored(db_session, program.id) == ("BTech", True)
    [audit] = await _audits(db_session)
    assert (audit.details["before"], audit.details["after"]) == (
        {"name": "Btech"},
        {"name": "BTech"},
    )


@pytest.mark.parametrize("name", ["IMBA", "imba", " Imba "])
async def test_renaming_to_another_programmes_name_in_any_case_is_409(
    db_session: AsyncSession, client_as: ClientAs, name: str
) -> None:
    admin = await make_staff(db_session)
    await make_program(db_session, name="IMBA")
    program = await make_program(db_session, name="MBA")

    resp = await client_as(admin).patch(_url(program), json={"name": name, "is_active": False})

    body = _assert_error(resp, 409, "DUPLICATE_RESOURCE")
    assert body["message"] == 'There is already a programme called "IMBA". Pick a different name.'
    assert await _stored(db_session, program.id) == ("MBA", True)
    assert await _audits(db_session) == []


async def test_switching_off_hides_it_from_onboarding_but_students_keep_it(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    frozen_time("2026-12-14T07:00:00+05:30")
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BBA")
    other = await make_program(db_session, name="BCom")
    student = await make_student(db_session, program=program)
    waiting = await make_student(db_session, status=VerificationStatus.PENDING, program=program)
    verified_until = student.verified_until
    assert verified_until is not None
    tennis, badminton = await make_venue(db_session), await make_venue(db_session)
    booking = await make_booking(
        db_session, student, tennis, datetime(2026, 12, 14, 10, tzinfo=IST)
    )
    admin_client = client_as(admin)

    resp = await admin_client.patch(_url(program), json={"is_active": False})

    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "id": program.id,
        "name": "BBA",
        "is_active": False,
        "students_count": 2,
    }
    [audit] = await _audits(db_session)
    assert (audit.details["before"], audit.details["after"]) == (
        {"is_active": True},
        {"is_active": False},
    )
    # Hidden from the onboarding dropdown, still on the Programmes page.
    student_client = client_as(student)
    assert (await student_client.get(PUBLIC_PATH)).json() == [{"id": other.id, "name": "BCom"}]
    assert program.id in [p["id"] for p in (await admin_client.get(PATH)).json()]
    # The students keep it: /me, the ID check and their access are unchanged.
    me = (await student_client.get("/api/v1/me")).json()
    assert me["program"] == {"id": program.id, "name": "BBA"}
    assert me["verification_status"] == "APPROVED"
    assert me["onboarding_complete"] is True
    assert me["verified_until"] == verified_until.isoformat()
    id_check = (await admin_client.get(f"/api/v1/admin/users/{waiting.id}")).json()
    assert id_check["program"] == {"id": program.id, "name": "BBA"}
    stmt = select(User.id, User.program_id, User.verification_status, User.verified_until)
    rows = dict(
        (row.id, row[1:])
        for row in await db_session.execute(stmt.where(User.id.in_([student.id, waiting.id])))
    )
    assert rows == {
        student.id: (program.id, VerificationStatus.APPROVED, verified_until),
        waiting.id: (program.id, VerificationStatus.PENDING, None),
    }
    # ...and can still book; the booking they had is untouched.
    assert (
        await db_session.scalar(select(Booking.status).where(Booking.id == booking.id))
        == BookingStatus.CONFIRMED
    )
    start = datetime(2026, 12, 14, 9, tzinfo=IST)
    new_booking = await student_client.post(
        "/api/v1/bookings",
        json={
            "venue_id": badminton.id,
            "start_time": start.isoformat(),
            "end_time": (start + timedelta(hours=1)).isoformat(),
        },
    )
    assert new_booking.status_code == 201, new_booking.text


async def test_switching_back_on_returns_it_to_onboarding(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BSc", is_active=False)
    client = client_as(admin)

    resp = await client.patch(_url(program), json={"is_active": True})

    assert resp.status_code == 200, resp.text
    assert resp.json()["is_active"] is True
    assert (await client.get(PUBLIC_PATH)).json() == [{"id": program.id, "name": "BSc"}]
    [audit] = await _audits(db_session)
    assert (audit.details["before"], audit.details["after"]) == (
        {"is_active": False},
        {"is_active": True},
    )


async def test_rename_and_switch_off_together_is_one_audit_row(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="IMBTech")

    resp = await client_as(admin).patch(
        _url(program), json={"name": "Integrated MBTech", "is_active": False}
    )

    assert resp.status_code == 200, resp.text
    [audit] = await _audits(db_session)
    assert audit.details["before"] == {"name": "IMBTech", "is_active": True}
    assert audit.details["after"] == {"name": "Integrated MBTech", "is_active": False}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": "BA"},
        {"name": "  BA  "},
        {"is_active": True},
        {"name": "BA", "is_active": True},
    ],
)
async def test_a_change_that_changes_nothing_is_200_without_an_audit_row(
    db_session: AsyncSession, client_as: ClientAs, body: dict[str, Any]
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BA")
    await make_student(db_session, program=program)

    resp = await client_as(admin).patch(_url(program), json=body)

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"id": program.id, "name": "BA", "is_active": True, "students_count": 1}
    assert await _audits(db_session) == []


async def test_unknown_programme_is_404(db_session: AsyncSession, client_as: ClientAs) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BA")

    for program_id in (program.id + 1, 0, -1, 2**31 - 1):
        resp = await client_as(admin).patch(_url(program_id), json={"is_active": False})
        body = _assert_error(resp, 404, "NOT_FOUND")
        assert body["message"] == "We couldn't find that programme."
    assert await _stored(db_session, program.id) == ("BA", True)
    assert await _audits(db_session) == []


async def test_create_rename_switch_off_and_on_write_one_audit_row_each(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    client = client_as(admin)

    created = await client.post(PATH, json={"name": "BDes"})
    program_id = created.json()["id"]
    renamed = await client.patch(_url(program_id), json={"name": "B.Des"})
    switched_off = await client.patch(_url(program_id), json={"is_active": False})
    switched_on = await client.patch(_url(program_id), json={"is_active": True})

    assert [r.status_code for r in (created, renamed, switched_off, switched_on)] == [
        201,
        200,
        200,
        200,
    ]
    audits = await _audits(db_session)
    assert [(a.action_type, a.target_id, a.actor_id) for a in audits] == [
        (AuditAction.PROGRAM_CREATED, str(program_id), admin.id),
        (AuditAction.PROGRAM_UPDATED, str(program_id), admin.id),
        (AuditAction.PROGRAM_UPDATED, str(program_id), admin.id),
        (AuditAction.PROGRAM_UPDATED, str(program_id), admin.id),
    ]
    assert [(a.details.get("before"), a.details["after"]) for a in audits] == [
        (None, {"name": "BDes", "is_active": True}),
        ({"name": "BDes"}, {"name": "B.Des"}),
        ({"is_active": True}, {"is_active": False}),
        ({"is_active": False}, {"is_active": True}),
    ]
    assert await _stored(db_session, program_id) == ("B.Des", True)


async def test_the_activity_log_reads_each_programme_change_as_a_sentence(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """The audit rows carry the ``details`` the #71 templates read (logging.md summary table)."""
    admin = await make_staff(db_session, full_name="Sonia Mehta")
    client = client_as(admin)

    created = await client.post(PATH, json={"name": "BDes"})
    program_id = created.json()["id"]
    await client.patch(_url(program_id), json={"name": "B.Des"})
    await client.patch(_url(program_id), json={"is_active": False})
    await client.patch(_url(program_id), json={"name": "Design", "is_active": True})
    hidden = await client.post(PATH, json={"name": "Old BCom", "is_active": False})

    resp = await client.get("/api/v1/admin/audit-logs", params={"target_type": "program"})

    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    # Rows are summarised with the programme's current name (the log reads the live row).
    assert sorted((i["target_id"], i["target_label"], i["summary"]) for i in items) == sorted(
        [
            (str(program_id), "Design", "Sonia Mehta added the programme Design"),
            (str(program_id), "Design", "Sonia Mehta renamed BDes to B.Des"),
            (str(program_id), "Design", "Sonia Mehta turned off the programme Design"),
            (
                str(program_id),
                "Design",
                "Sonia Mehta renamed B.Des to Design and turned on the programme Design",
            ),
            (
                str(hidden.json()["id"]),
                "Old BCom",
                "Sonia Mehta added the programme Old BCom (hidden from sign-up)",
            ),
        ]
    )
    assert {i["actor_name"] for i in items} == {"Sonia Mehta"}


async def test_programme_writes_never_change_the_validity_period_or_any_student(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """ADR-012: a programme has no length, so nothing about access is recomputed."""
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BTech")
    student = await make_student(db_session, program=program)
    before = (student.verification_status, student.verified_until, student.program_id)
    client = client_as(admin)

    await client.patch(_url(program), json={"name": "B.Tech"})
    await client.patch(_url(program), json={"is_active": False})

    stmt = select(User.verification_status, User.verified_until, User.program_id).where(
        User.id == student.id
    )
    assert tuple((await db_session.execute(stmt)).one()) == before
    assert student.verified_until is not None
    assert student.verified_until > today_ist()


# --- Repository --------------------------------------------------------------------------------


async def test_student_counts_can_be_limited_to_some_programmes(db_session: AsyncSession) -> None:
    btech = await make_program(db_session, name="BTech")
    imba = await make_program(db_session, name="IMBA")
    unused = await make_program(db_session, name="BA")
    await make_student(db_session, program=btech)
    await make_student(db_session, program=btech)
    await make_student(db_session, program=imba)

    assert await programs_repo.student_counts(db_session) == {btech.id: 2, imba.id: 1}
    assert await programs_repo.student_counts(db_session, [imba.id, unused.id]) == {imba.id: 1}
    assert await programs_repo.student_counts(db_session, []) == {}


async def test_find_by_name_ignoring_case_can_leave_one_programme_out(
    db_session: AsyncSession,
) -> None:
    btech = await make_program(db_session, name="BTech")

    assert await programs_repo.find_by_name_ignoring_case(db_session, "BTECH") == btech
    assert await programs_repo.find_by_name_ignoring_case(db_session, "B_ech") is None
    assert (
        await programs_repo.find_by_name_ignoring_case(db_session, "btech", exclude_id=btech.id)
        is None
    )
