"""POST /api/v1/admin/users/bulk-approve: "Approve several at once" against PostgreSQL (#41).

The settings row holds the documented defaults (``verification_validity_months`` = 6, ADR-012),
so every approved student gets a date and nobody waits for one. Each student is decided on their
own: only the students that can be approved are, the rest are listed in ``skipped`` with a reason
and keep their row, audit trail and outbox untouched.
"""

import time
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST, today_ist
from app.models import AuditLog, EmailOutbox, User
from app.models.enums import RejectionCode, Role, VerificationStatus
from app.repositories import users as users_repo
from tests.conftest import ClientAs, FreezeTime
from tests.factories import make_program, make_settings, make_staff, make_student

pytestmark = pytest.mark.db

S = VerificationStatus
URL = "/api/v1/admin/users/bulk-approve"


def _entry(student: User, uploaded_at: datetime | None = None) -> dict[str, str]:
    """What the ID checks page sends for one ticked student: the photos' upload time it showed."""
    seen = uploaded_at if uploaded_at is not None else student.id_card_uploaded_at
    assert seen is not None
    return {"user_id": str(student.id), "expected_id_card_uploaded_at": seen.isoformat()}


def _body(*students: User, **fields: Any) -> dict[str, Any]:
    return {"students": [_entry(student) for student in students], **fields}


async def _audit_rows(db: AsyncSession, student: User | uuid.UUID) -> list[AuditLog]:
    target = student.id if isinstance(student, User) else student
    stmt = select(AuditLog).where(AuditLog.target_id == str(target))
    return list((await db.scalars(stmt)).all())


async def _emails(db: AsyncSession, student: User) -> list[EmailOutbox]:
    stmt = select(EmailOutbox).where(EmailOutbox.to_email == student.email)
    return list((await db.scalars(stmt)).all())


async def _untouched(db: AsyncSession, student: User, status: VerificationStatus) -> None:
    approved_at = student.approved_at
    await db.refresh(student)
    assert student.verification_status == status
    assert student.approved_at == approved_at
    assert await _audit_rows(db, student) == []
    assert await _emails(db, student) == []


def _skipped(resp_json: dict[str, Any]) -> dict[str, str]:
    return {item["id"]: item["reason"] for item in resp_json["skipped"]}


def _approved_ids(resp_json: dict[str, Any]) -> list[str]:
    return [item["id"] for item in resp_json["approved"]]


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


async def test_waiting_students_are_approved_with_their_own_audit_row_and_email(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    frozen_time("2026-12-12T10:00:00+05:30")
    admin = await make_staff(db_session, role=Role.RECEPTION_ADMIN, full_name="Ravi Kumar")
    students = [await make_student(db_session, status=S.PENDING) for _ in range(3)]

    resp = await client_as(admin).post(URL, json=_body(*students))

    assert resp.status_code == 200, resp.text
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.json() == {
        "approved": [
            {
                "id": str(student.id),
                "full_name": student.full_name,
                "verified_until": "2027-06-12",
                "source": "validity_months",
            }
            for student in students
        ],
        "skipped": [],
        "approved_count": 3,
    }
    batch_ids = set()
    for student in students:
        await db_session.refresh(student)
        assert student.verification_status == S.APPROVED
        assert student.verified_until == date(2027, 6, 12)
        assert student.approved_by == admin.id
        assert student.approved_at is not None
        audits = await _audit_rows(db_session, student)
        assert len(audits) == 1
        audit = audits[0]
        assert (audit.action_type, audit.target_type, audit.actor_id) == (
            "ID_APPROVED",
            "user",
            admin.id,
        )
        assert audit.details["bulk"] is True
        assert audit.details["source"] == "validity_months"
        assert audit.details["before"] == {"verification_status": "PENDING", "verified_until": None}
        assert audit.details["after"] == {
            "verification_status": "APPROVED",
            "verified_until": "2027-06-12",
        }
        batch_ids.add(audit.details["batch_id"])
        emails = await _emails(db_session, student)
        assert len(emails) == 1
        assert emails[0].template == "VERIFICATION_APPROVED"
        assert emails[0].status == "PENDING"  # queued; the worker throttles sending
        assert emails[0].payload == {"full_name": student.full_name, "verified_until": "2027-06-12"}
    assert len(batch_ids) == 1
    assert uuid.UUID(batch_ids.pop())  # one shared batch id, a UUID


async def test_the_activity_log_shows_each_bulk_approval_as_one(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    """``GET /admin/audit-logs`` reads a bulk row as a bulk approval (logging.md "Reading the
    Activity log": bulk adds "bulk approval"); a single approval keeps the plain sentence."""
    frozen_time("2026-12-12T10:00:00+05:30")
    approver = await make_staff(db_session, role=Role.RECEPTION_ADMIN, full_name="Ravi Kumar")
    owner = await make_staff(db_session, full_name="Sonia Mehta")
    in_batch = await make_student(db_session, status=S.PENDING, full_name="Riya Shah")
    alone = await make_student(db_session, status=S.PENDING, full_name="Aarav Patel")

    bulk = await client_as(approver).post(URL, json=_body(in_batch))
    single = await client_as(approver).patch(
        f"/api/v1/admin/users/{alone.id}/status", json={"status": "APPROVED"}
    )
    log = await client_as(owner).get(
        "/api/v1/admin/audit-logs", params={"action_type": "ID_APPROVED"}
    )

    assert (bulk.status_code, single.status_code, log.status_code) == (200, 200, 200), log.text
    summaries = {item["target_id"]: item["summary"] for item in log.json()["items"]}
    assert summaries == {
        str(in_batch.id): (
            "Ravi Kumar approved Riya Shah's ID (bulk approval, can book until 12 Jun 2027)"
        ),
        str(alone.id): "Ravi Kumar approved Aarav Patel's ID (can book until 12 Jun 2027)",
    }


async def test_a_mixed_batch_puts_each_id_in_the_right_list_in_request_order(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    ok_first = await make_student(db_session, status=S.PENDING)
    already = await make_student(db_session, status=S.APPROVED)
    revoked = await make_student(
        db_session, status=S.REVOKED, rejection_code=RejectionCode.OTHER, rejected_by=admin.id
    )
    expired = await make_student(db_session, status=S.EXPIRED)
    lapsed = await make_student(
        db_session, status=S.APPROVED, verified_until=today_ist() - timedelta(days=1)
    )
    incomplete = await make_student(db_session, status=S.PENDING, admission_year=None)
    changed = await make_student(db_session, status=S.PENDING)
    staff = await make_staff(db_session, role=Role.VIEW_ONLY)
    unknown = uuid.uuid4()
    ok_last = await make_student(db_session, status=S.PENDING)
    assert changed.id_card_uploaded_at is not None
    seen_before_reupload = changed.id_card_uploaded_at - timedelta(minutes=5)
    staff_seen = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    body = {
        "students": [
            _entry(ok_first),
            _entry(already),
            _entry(revoked),
            _entry(expired),
            _entry(lapsed),
            _entry(incomplete),
            _entry(changed, seen_before_reupload),
            {"user_id": str(staff.id), "expected_id_card_uploaded_at": staff_seen.isoformat()},
            {"user_id": str(unknown), "expected_id_card_uploaded_at": staff_seen.isoformat()},
            _entry(ok_last),
        ]
    }
    resp = await client_as(admin).post(URL, json=body)

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert _approved_ids(data) == [str(ok_first.id), str(ok_last.id)]
    assert data["approved_count"] == 2
    assert data["skipped"] == [
        {"id": str(already.id), "reason": "NOT_PENDING"},
        {"id": str(revoked.id), "reason": "NOT_PENDING"},
        {"id": str(expired.id), "reason": "NOT_PENDING"},
        {"id": str(lapsed.id), "reason": "NOT_PENDING"},
        {"id": str(incomplete.id), "reason": "INCOMPLETE"},
        {"id": str(changed.id), "reason": "PHOTOS_CHANGED"},
        {"id": str(staff.id), "reason": "NOT_FOUND"},
        {"id": str(unknown), "reason": "NOT_FOUND"},
    ]
    for student, status in [
        (already, S.APPROVED),
        (revoked, S.REVOKED),
        (expired, S.EXPIRED),
        (lapsed, S.APPROVED),
        (incomplete, S.PENDING),
        (changed, S.PENDING),
    ]:
        await _untouched(db_session, student, status)
    await db_session.refresh(staff)
    assert staff.role == Role.VIEW_ONLY
    assert await _audit_rows(db_session, staff) == []
    assert await _audit_rows(db_session, unknown) == []
    for student in (ok_first, ok_last):
        await db_session.refresh(student)
        assert student.verification_status == S.APPROVED


async def test_one_reupload_in_a_batch_of_ten_skips_only_that_student(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    students = [await make_student(db_session, status=S.PENDING) for _ in range(10)]
    body = _body(*students)
    # The fourth student sends new photos after the approver looked at the old ones.
    reuploaded = students[3]
    reuploaded.id_card_uploaded_at = datetime.now(UTC) + timedelta(seconds=1)
    await db_session.flush()

    resp = await client_as(admin).post(URL, json=body)

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["approved_count"] == 9
    assert _approved_ids(data) == [str(s.id) for s in students if s is not reuploaded]
    assert data["skipped"] == [{"id": str(reuploaded.id), "reason": "PHOTOS_CHANGED"}]
    await _untouched(db_session, reuploaded, S.PENDING)
    approved_audits = await db_session.scalar(
        select(func.count()).where(AuditLog.action_type == "ID_APPROVED")
    )
    approved_emails = await db_session.scalar(
        select(func.count()).where(EmailOutbox.template == "VERIFICATION_APPROVED")
    )
    assert (approved_audits, approved_emails) == (9, 9)


async def test_photos_deleted_since_the_approver_looked_count_as_changed(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """Deleting the photos clears ``id_card_uploaded_at`` (#44), so it no longer matches."""
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    body = _body(student)
    student.id_card_front_path = None
    student.id_card_back_path = None
    student.id_card_uploaded_at = None
    student.id_card_consent_at = None
    await db_session.flush()

    resp = await client_as(admin).post(URL, json=body)

    assert resp.status_code == 200, resp.text
    assert resp.json()["skipped"] == [{"id": str(student.id), "reason": "PHOTOS_CHANGED"}]
    await _untouched(db_session, student, S.PENDING)


async def test_the_expected_upload_time_is_compared_as_an_instant(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """The page shows upload times in IST; the same instant written in UTC matches as well."""
    admin = await make_staff(db_session)
    shown_in_utc = await make_student(db_session, status=S.PENDING)
    shown_in_ist = await make_student(db_session, status=S.PENDING)
    assert shown_in_utc.id_card_uploaded_at is not None
    assert shown_in_ist.id_card_uploaded_at is not None

    resp = await client_as(admin).post(
        URL,
        json={
            "students": [
                _entry(shown_in_utc, shown_in_utc.id_card_uploaded_at.astimezone(UTC)),
                _entry(shown_in_ist, shown_in_ist.id_card_uploaded_at.astimezone(IST)),
            ]
        },
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["approved_count"] == 2


async def test_a_shared_date_is_used_for_every_eligible_student(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    students = [await make_student(db_session, status=S.PENDING) for _ in range(3)]
    approved_already = await make_student(db_session, status=S.APPROVED)
    until = today_ist() + timedelta(days=400)

    resp = await client_as(admin).post(
        URL, json=_body(*students, approved_already, verified_until=until.isoformat())
    )

    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["approved_count"] == 3
    assert {item["verified_until"] for item in data["approved"]} == {until.isoformat()}
    assert {item["source"] for item in data["approved"]} == {"manual"}
    assert data["skipped"] == [{"id": str(approved_already.id), "reason": "NOT_PENDING"}]
    for student in students:
        await db_session.refresh(student)
        assert student.verified_until == until
        audits = await _audit_rows(db_session, student)
        assert audits[0].details["source"] == "manual"
    await db_session.refresh(approved_already)
    assert approved_already.verified_until != until


@pytest.mark.parametrize(
    ("instant", "requested", "ok"),
    [
        ("2026-12-12T00:10:00+05:30", "2026-12-12", True),  # today in IST (still 11 Dec in UTC)
        ("2026-12-12T00:10:00+05:30", "2026-12-11", False),
        ("2026-12-11T23:50:00+05:30", "2036-12-11", True),  # exactly ten years ahead
        ("2026-12-11T23:50:00+05:30", "2036-12-12", False),
    ],
)
async def test_the_shared_date_follows_the_single_approval_range(
    db_session: AsyncSession,
    client_as: ClientAs,
    frozen_time: FreezeTime,
    instant: str,
    requested: str,
    ok: bool,
) -> None:
    frozen_time(instant)
    admin = await make_staff(db_session)
    students = [await make_student(db_session, status=S.PENDING) for _ in range(2)]

    resp = await client_as(admin).post(URL, json=_body(*students, verified_until=requested))

    if ok:
        assert resp.status_code == 200, resp.text
        assert resp.json()["approved_count"] == 2
        return
    assert resp.status_code == 400, resp.text
    assert resp.json()["error_code"] == "VERIFICATION_EXPIRY_REQUIRED"
    assert resp.json()["message"] == "Pick an expiry date from today to 10 years ahead."
    for student in students:
        await _untouched(db_session, student, S.PENDING)


async def test_sending_the_same_batch_twice_approves_nobody_twice(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    students = [await make_student(db_session, status=S.PENDING) for _ in range(3)]
    body = _body(*students)
    client = client_as(admin)

    first = await client.post(URL, json=body)
    replay = await client.post(URL, json=body)

    assert first.status_code == 200, first.text
    assert first.json()["approved_count"] == 3
    assert replay.status_code == 200, replay.text
    assert replay.json() == {
        "approved": [],
        "skipped": [{"id": str(s.id), "reason": "NOT_PENDING"} for s in students],
        "approved_count": 0,
    }
    for student in students:
        assert len(await _audit_rows(db_session, student)) == 1
        assert len(await _emails(db_session, student)) == 1


async def test_a_batch_where_nobody_can_be_approved_is_still_200(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)

    resp = await client_as(admin).post(
        URL,
        json={
            "students": [
                {
                    "user_id": str(uuid.uuid4()),
                    "expected_id_card_uploaded_at": "2026-12-12T10:00:00+05:30",
                }
            ]
        },
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["approved_count"] == 0
    assert [item["reason"] for item in resp.json()["skipped"]] == ["NOT_FOUND"]


async def test_a_full_page_of_100_students_is_approved_within_two_seconds(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session)
    students = [
        await make_student(db_session, status=S.PENDING, program=program) for _ in range(100)
    ]
    client = client_as(admin)
    body = _body(*students)

    started = time.perf_counter()
    resp = await client.post(URL, json=body)
    elapsed = time.perf_counter() - started

    assert resp.status_code == 200, resp.text
    assert resp.json()["approved_count"] == 100
    assert elapsed < 2.0, f"100 approvals took {elapsed:.2f} s"
    outbox = await db_session.scalar(
        select(func.count()).where(EmailOutbox.template == "VERIFICATION_APPROVED")
    )
    assert outbox == 100


def _uploaded(offset: str = "+05:30") -> str:
    return f"2026-12-12T10:00:00{offset}"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"students": []},
        {"students": None},
        {"students": "all"},
        {"user_ids": [str(uuid.UUID(int=1))]},  # the pre-#41 shape
        {"students": [str(uuid.UUID(int=1))]},
        {"students": [{"user_id": str(uuid.UUID(int=1))}]},  # no upload time
        {"students": [{"user_id": str(uuid.UUID(int=1)), "expected_id_card_uploaded_at": None}]},
        {"students": [{"user_id": "not-a-uuid", "expected_id_card_uploaded_at": _uploaded()}]},
        # A time without a UTC offset cannot be compared with the stored instant.
        {
            "students": [
                {"user_id": str(uuid.UUID(int=1)), "expected_id_card_uploaded_at": _uploaded("")}
            ]
        },
        {
            "students": [
                {
                    "user_id": str(uuid.UUID(int=1)),
                    "expected_id_card_uploaded_at": _uploaded(),
                    "status": "APPROVED",
                }
            ]
        },
        {
            "students": [
                {"user_id": str(uuid.UUID(int=1)), "expected_id_card_uploaded_at": _uploaded()}
            ],
            "verified_until": "2027-02-30",
        },
        {
            "students": [
                {"user_id": str(uuid.UUID(int=1)), "expected_id_card_uploaded_at": _uploaded()}
            ],
            "approved_by": str(uuid.UUID(int=2)),
        },
        # 101 students: more than one page.
        {
            "students": [
                {"user_id": str(uuid.UUID(int=n)), "expected_id_card_uploaded_at": _uploaded()}
                for n in range(1, 102)
            ]
        },
    ],
)
async def test_a_malformed_body_is_a_validation_error(
    db_session: AsyncSession, client_as: ClientAs, body: dict[str, Any]
) -> None:
    admin = await make_staff(db_session)

    resp = await client_as(admin).post(URL, json=body)

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


async def test_a_student_listed_twice_is_a_validation_error_and_changes_nothing(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    other = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).post(
        URL, json={"students": [_entry(student), _entry(other), _entry(student)]}
    )

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    await _untouched(db_session, student, S.PENDING)
    await _untouched(db_session, other, S.PENDING)


async def test_exactly_100_students_is_accepted(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    body = {
        "students": [
            {"user_id": str(uuid.UUID(int=n)), "expected_id_card_uploaded_at": _uploaded()}
            for n in range(1, 101)
        ]
    }

    resp = await client_as(admin).post(URL, json=body)

    assert resp.status_code == 200, resp.text
    assert len(resp.json()["skipped"]) == 100


@pytest.mark.parametrize("role", [Role.VIEW_ONLY, Role.STUDENT])
async def test_view_only_and_students_are_forbidden(
    db_session: AsyncSession, client_as: ClientAs, role: Role
) -> None:
    caller = (
        await make_student(db_session)
        if role == Role.STUDENT
        else await make_staff(db_session, role=role)
    )
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(caller).post(URL, json=_body(student))

    assert resp.status_code == 403
    expected = "FORBIDDEN" if role == Role.STUDENT else "FORBIDDEN_ROLE"
    assert resp.json()["error_code"] == expected
    await _untouched(db_session, student, S.PENDING)


async def test_a_reception_admin_outside_id_approver_roles_is_forbidden(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, id_approver_roles=["super_admin"])
    reception = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(reception).post(URL, json=_body(student))

    assert resp.status_code == 403
    assert resp.json()["error_code"] == "FORBIDDEN_ROLE"
    await _untouched(db_session, student, S.PENDING)


async def test_approved_students_can_sign_in_to_booking(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).post(URL, json=_body(student))
    me = await client_as(student).get("/api/v1/me")

    assert resp.status_code == 200, resp.text
    assert me.json()["verification_status"] == "APPROVED"
    assert me.json()["verified_until"] == resp.json()["approved"][0]["verified_until"]


# --- users_repo.lock_students_for_no_key_update ---------------------------------------------


async def test_the_batch_lock_returns_only_students_in_id_order(db_session: AsyncSession) -> None:
    """The students are inserted in descending ``id`` order, so a plain scan would return them
    reversed; and the statement itself must lock ``ORDER BY users.id`` (not by chance)."""
    staff = await make_staff(db_session)
    for n in (4, 3, 2, 1):
        await make_student(db_session, status=S.PENDING, id=uuid.UUID(int=n))
    asked = [uuid.UUID(int=3), staff.id, uuid.uuid4(), uuid.UUID(int=4), uuid.UUID(int=1)]
    statements: list[str] = []

    def _capture(
        conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool
    ) -> None:
        statements.append(statement)

    connection = (await db_session.connection()).sync_connection
    assert connection is not None
    event.listen(connection, "before_cursor_execute", _capture)
    try:
        locked = await users_repo.lock_students_for_no_key_update(db_session, asked)
    finally:
        event.remove(connection, "before_cursor_execute", _capture)

    assert [row.id for row in locked] == [uuid.UUID(int=n) for n in (1, 3, 4)]
    [lock_sql] = [sql for sql in statements if "FOR NO KEY UPDATE" in sql]
    assert "ORDER BY users.id" in lock_sql
    assert await users_repo.lock_students_for_no_key_update(db_session, []) == []
