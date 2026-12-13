"""PATCH /api/v1/admin/users/{id}/status: approve an ID against PostgreSQL (#39).

Each test starts from the documented settings (``verification_validity_months`` = 6, ADR-012)
and checks the response, the stored row, and the one audit row and one email row.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, date, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import today_ist
from app.models import AuditLog, EmailOutbox, User
from app.models.enums import RejectionCode, Role, VerificationStatus
from app.services.verification import add_months, assert_can_book
from tests.conftest import ClientAs
from tests.factories import make_settings, make_staff, make_student

pytestmark = pytest.mark.db

S = VerificationStatus


def _url(user: User | uuid.UUID) -> str:
    user_id = user.id if isinstance(user, User) else user
    return f"/api/v1/admin/users/{user_id}/status"


def _body(**fields: Any) -> dict[str, Any]:
    return {"status": "APPROVED", **fields}


async def _audit_rows(db: AsyncSession, student: User) -> list[AuditLog]:
    stmt = select(AuditLog).where(AuditLog.target_id == str(student.id))
    return list((await db.scalars(stmt)).all())


async def _emails(db: AsyncSession, student: User) -> list[EmailOutbox]:
    stmt = select(EmailOutbox).where(EmailOutbox.to_email == student.email)
    return list((await db.scalars(stmt)).all())


async def _unchanged(db: AsyncSession, student: User, status: VerificationStatus) -> None:
    await db.refresh(student)
    assert student.verification_status == status
    assert student.approved_at is None
    assert await _audit_rows(db, student) == []
    assert await _emails(db, student) == []


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session, verification_validity_months=6)


async def test_a_pending_student_is_approved_with_the_computed_date(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session, role=Role.RECEPTION_ADMIN, full_name="Ravi Kumar")
    student = await make_student(db_session, status=S.PENDING)
    today = today_ist()

    resp = await client_as(admin).patch(
        _url(student), json=_body(verified_until=None, expected_status="PENDING")
    )

    assert resp.status_code == 200, resp.text
    item = resp.json()
    assert item["id"] == str(student.id)
    assert item["verification_status"] == "APPROVED"
    assert date.fromisoformat(item["verified_until"]) > today
    assert item["proposed_verified_until"] == item["verified_until"]
    assert item["proposed_verified_until_source"] == "validity_months"
    assert item["approved_by"] == {"id": str(admin.id), "full_name": "Ravi Kumar"}
    assert item["approved_at"] is not None
    await db_session.refresh(student)
    assert student.verification_status == S.APPROVED
    assert student.approved_by == admin.id
    assert student.expiry_reminder_sent_at is None
    audits = await _audit_rows(db_session, student)
    assert len(audits) == 1
    assert audits[0].action_type == "ID_APPROVED"
    assert audits[0].target_type == "user"
    assert audits[0].actor_id == admin.id
    assert audits[0].details["source"] == "validity_months"
    assert audits[0].details["before"]["verification_status"] == "PENDING"
    assert audits[0].details["after"]["verification_status"] == "APPROVED"
    assert audits[0].details["after"]["verified_until"] == item["verified_until"]
    emails = await _emails(db_session, student)
    assert len(emails) == 1
    assert emails[0].template == "VERIFICATION_APPROVED"
    assert emails[0].payload == {
        "full_name": student.full_name,
        "verified_until": item["verified_until"],
    }


async def test_the_approved_student_can_book(db_session: AsyncSession, client_as: ClientAs) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student), json=_body())
    assert resp.status_code == 200, resp.text

    me = await client_as(student).get("/api/v1/me")
    assert me.json()["verification_status"] == "APPROVED"
    await db_session.refresh(student)
    assert_can_book(student, today_ist())


async def test_a_manual_date_overrides_the_computed_one_and_may_be_later(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    later = today_ist() + timedelta(days=700)

    resp = await client_as(admin).patch(_url(student), json=_body(verified_until=later.isoformat()))

    assert resp.status_code == 200, resp.text
    assert resp.json()["verified_until"] == later.isoformat()
    audits = await _audit_rows(db_session, student)
    assert audits[0].details["source"] == "manual"


async def test_the_default_settings_approve_without_a_date(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """A fresh install (``INSERT ... (id)``) has a 6-month rule: no date is ever required."""
    await make_settings(db_session)  # the documented defaults
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    listing = await client_as(admin).get(f"/api/v1/admin/users/{student.id}")
    resp = await client_as(admin).patch(_url(student), json=_body(verified_until=None))

    expected = add_months(today_ist(), 6).isoformat()
    assert listing.json()["proposed_verified_until"] == expected
    assert listing.json()["proposed_verified_until_source"] == "validity_months"
    assert resp.status_code == 200, resp.text
    assert resp.json()["verified_until"] == expected
    assert (await _audit_rows(db_session, student))[0].details["source"] == "validity_months"


@pytest.mark.parametrize("months", [1, 60])
async def test_the_computed_date_follows_the_configured_period(
    db_session: AsyncSession, client_as: ClientAs, months: int
) -> None:
    await make_settings(db_session, verification_validity_months=months)
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student), json=_body())

    assert resp.status_code == 200, resp.text
    assert resp.json()["verified_until"] == add_months(today_ist(), months).isoformat()
    assert resp.json()["proposed_verified_until"] == resp.json()["verified_until"]


async def test_a_manual_date_shorter_than_the_period_approves(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    until = today_ist() + timedelta(days=30)

    resp = await client_as(admin).patch(_url(student), json=_body(verified_until=until.isoformat()))

    assert resp.status_code == 200, resp.text
    assert resp.json()["verified_until"] == until.isoformat()
    assert (await _audit_rows(db_session, student))[0].details["source"] == "manual"


def _ten_years() -> date:
    return add_months(today_ist(), 120)


@pytest.mark.parametrize(
    ("requested", "ok"),
    [
        (lambda: today_ist(), True),
        (lambda: today_ist() - timedelta(days=1), False),
        (lambda: _ten_years(), True),
        (lambda: _ten_years() + timedelta(days=1), False),
        (lambda: date(9999, 12, 31), False),
        (lambda: date(1, 1, 1), False),
    ],
    ids=["today", "yesterday", "ten-years", "ten-years-plus-a-day", "year-9999", "year-1"],
)
async def test_a_manual_date_must_be_from_today_to_ten_years_ahead(
    db_session: AsyncSession, client_as: ClientAs, requested: Callable[[], date], ok: bool
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    value = requested().isoformat()

    resp = await client_as(admin).patch(_url(student), json=_body(verified_until=value))

    if ok:
        assert resp.status_code == 200, resp.text
        assert resp.json()["verified_until"] == value
        return
    assert resp.status_code == 400
    assert resp.json()["error_code"] == "VERIFICATION_EXPIRY_REQUIRED"
    assert resp.json()["message"] == "Pick an expiry date from today to 10 years ahead."
    await _unchanged(db_session, student, S.PENDING)


async def test_a_revoked_student_is_approved_and_the_rejection_is_cleared(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(
        db_session,
        status=S.REVOKED,
        rejection_code=RejectionCode.OTHER,
        rejection_message="Retake",
        rejected_by=admin.id,
    )

    resp = await client_as(admin).patch(_url(student), json=_body())

    assert resp.status_code == 200, resp.text
    assert resp.json()["verification_status"] == "APPROVED"
    assert resp.json()["rejection"] is None
    await db_session.refresh(student)
    assert student.rejection_code is None
    assert student.rejected_by is None


async def test_an_expired_student_is_approved_again(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.EXPIRED)

    resp = await client_as(admin).patch(_url(student), json=_body(expected_status="EXPIRED"))

    assert resp.status_code == 200, resp.text
    assert date.fromisoformat(resp.json()["verified_until"]) > today_ist()


async def test_a_lapsed_approval_the_sweep_has_not_recorded_is_renewed(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(
        db_session, status=S.APPROVED, verified_until=today_ist() - timedelta(days=2)
    )

    resp = await client_as(admin).patch(_url(student), json=_body(expected_status="EXPIRED"))

    assert resp.status_code == 200, resp.text
    assert date.fromisoformat(resp.json()["verified_until"]) > today_ist()


@pytest.mark.parametrize("status", [S.REVOKED, S.EXPIRED])
async def test_a_revoked_or_expired_student_without_photos_is_refused(
    db_session: AsyncSession, client_as: ClientAs, status: VerificationStatus
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=status)
    student.id_card_front_path = None
    student.id_card_back_path = None
    await db_session.flush()

    resp = await client_as(admin).patch(_url(student), json=_body())

    assert resp.status_code == 400
    assert resp.json()["error_code"] == "INVALID_ONBOARDING"
    assert resp.json()["message"] == "This student hasn't sent their details and photos yet."
    await _unchanged(db_session, student, status)


async def test_incomplete_onboarding_is_refused(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING, with_id_card=False)

    resp = await client_as(admin).patch(_url(student), json=_body())

    assert resp.status_code == 400
    assert resp.json()["error_code"] == "INVALID_ONBOARDING"
    await _unchanged(db_session, student, S.PENDING)


async def test_an_approved_student_cannot_be_approved_again(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.APPROVED)

    resp = await client_as(admin).patch(_url(student), json=_body())

    assert resp.status_code == 409
    assert resp.json()["error_code"] == "INVALID_STATUS_TRANSITION"
    assert await _audit_rows(db_session, student) == []
    assert await _emails(db_session, student) == []


async def test_a_stale_expected_status_is_a_conflict(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.REVOKED)

    resp = await client_as(admin).patch(_url(student), json=_body(expected_status="PENDING"))

    assert resp.status_code == 409
    assert resp.json()["error_code"] == "INVALID_STATUS_TRANSITION"
    await _unchanged(db_session, student, S.REVOKED)


async def test_the_photos_the_approver_saw_are_still_on_file_so_the_student_is_approved(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    seen = (await client_as(admin).get(f"/api/v1/admin/users/{student.id}")).json()

    resp = await client_as(admin).patch(
        _url(student),
        json=_body(
            expected_status="PENDING",
            expected_id_card_uploaded_at=seen["id_card_uploaded_at"],
        ),
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["verification_status"] == "APPROVED"


async def test_the_same_instant_in_another_offset_still_matches(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    assert student.id_card_uploaded_at is not None
    as_utc = student.id_card_uploaded_at.astimezone(UTC).isoformat()

    resp = await client_as(admin).patch(
        _url(student), json=_body(expected_id_card_uploaded_at=as_utc)
    )

    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize("status", [S.PENDING, S.REVOKED, S.EXPIRED])
async def test_photos_replaced_after_the_approver_saw_them_are_a_conflict(
    db_session: AsyncSession, client_as: ClientAs, status: VerificationStatus
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=status)
    assert student.id_card_uploaded_at is not None
    older = (student.id_card_uploaded_at - timedelta(seconds=1)).isoformat()

    resp = await client_as(admin).patch(
        _url(student), json=_body(expected_id_card_uploaded_at=older)
    )

    assert resp.status_code == 409
    assert resp.json()["error_code"] == "ID_PHOTOS_CHANGED"
    await _unchanged(db_session, student, status)


async def test_a_seen_upload_time_without_an_offset_is_a_validation_error(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(
        _url(student), json=_body(expected_id_card_uploaded_at="2026-12-11T14:20:00")
    )

    assert resp.status_code == 422
    await _unchanged(db_session, student, S.PENDING)


async def test_staff_and_unknown_ids_are_not_found(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    other_staff = await make_staff(db_session, role=Role.VIEW_ONLY)

    for target in (other_staff.id, uuid.uuid4()):
        resp = await client_as(admin).patch(_url(target), json=_body())
        assert resp.status_code == 404
        assert resp.json()["error_code"] == "NOT_FOUND"


@pytest.mark.parametrize(
    "body",
    [
        {"status": "REVOKED"},
        {"status": "APPROVED", "verified_until": "not-a-date"},
        {"status": "APPROVED", "extra": 1},
        {},
    ],
)
async def test_a_malformed_body_is_a_validation_error(
    db_session: AsyncSession, client_as: ClientAs, body: dict[str, Any]
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student), json=body)

    assert resp.status_code == 422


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

    resp = await client_as(caller).patch(_url(student), json=_body())

    assert resp.status_code == 403
    await _unchanged(db_session, student, S.PENDING)


async def test_a_reception_admin_outside_id_approver_roles_is_forbidden(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, id_approver_roles=["super_admin"])
    reception = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(reception).patch(_url(student), json=_body())

    assert resp.status_code == 403
    await _unchanged(db_session, student, S.PENDING)


async def test_the_list_and_detail_carry_the_proposed_date(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    detail = await client_as(admin).get(f"/api/v1/admin/users/{student.id}")

    assert detail.status_code == 200
    assert detail.json()["proposed_verified_until"] is not None
    assert detail.json()["proposed_verified_until_source"] == "validity_months"
