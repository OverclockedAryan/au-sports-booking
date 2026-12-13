"""The 6-month renewal end to end (ADR-012, #148): EXPIRED -> re-upload -> PENDING -> approved.

Business rules Rule 5 "Renewal": an ``EXPIRED`` student re-sends their ID photos through the
pre-filled onboarding flow (programme and year from ``GET /me``), returns to ``PENDING`` and an ID
approver (Reception admin or Super admin) approves them again for today + 6 months. Accepting the
terms again at each renewal is #150 and not built yet.
"""

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.core.time import now_utc
from app.models import AuditLog, EmailOutbox
from app.models.enums import Role, VerificationStatus
from app.models.program import Program
from app.models.user import User
from app.services.verification import assert_can_book
from tests import imaging
from tests.conftest import ClientAs, FreezeTime, make_test_config
from tests.factories import make_program, make_settings, make_staff, make_student

pytestmark = pytest.mark.db

S = VerificationStatus
TODAY = date(2026, 12, 12)
NOW = "2026-12-12T11:00:00+05:30"
ONBOARDING = "/api/v1/me/onboarding"


@pytest.fixture
def test_config(tmp_path: Path) -> AppConfig:
    root = tmp_path / "id-cards"
    root.mkdir()
    return make_test_config(ID_CARD_STORAGE_DIR=root)


@pytest.fixture(autouse=True)
async def _settings_and_clock(db_session: AsyncSession, frozen_time: FreezeTime) -> None:
    frozen_time(NOW)
    await make_settings(db_session)  # verification_validity_months = 6 (ADR-012)


def _photos() -> dict[str, tuple[str, bytes, str]]:
    return {
        "front_image": ("front.jpg", imaging.encode((640, 480), "JPEG"), "image/jpeg"),
        "back_image": ("back.png", imaging.encode((640, 480), "PNG"), "image/png"),
    }


async def _resend_from_me(client: httpx.AsyncClient) -> httpx.Response:
    """What the re-verify screen does: pre-fill programme and year from ``GET /me``."""
    me = (await client.get("/api/v1/me")).json()
    data = {
        "program_id": str(me["program"]["id"]),
        "admission_year": str(me["admission_year"]),
        "consent": "true",
    }
    return await client.post(ONBOARDING, data=data, files=_photos())


async def _expired_student(db: AsyncSession, program: Program, **fields: Any) -> User:
    values: dict[str, Any] = {
        "status": S.EXPIRED,
        "program": program,
        "admission_year": 2024,
        "verified_until": TODAY - timedelta(days=3),
        "expiry_reminder_sent_at": now_utc() - timedelta(days=40),
    }
    values.update(fields)
    return await make_student(db, **values)


async def _audits(db: AsyncSession, student: User) -> list[AuditLog]:
    stmt = select(AuditLog).where(AuditLog.target_id == str(student.id))
    return list((await db.scalars(stmt.order_by(AuditLog.created_at))).all())


async def _emails(db: AsyncSession, student: User) -> list[EmailOutbox]:
    stmt = select(EmailOutbox).where(EmailOutbox.to_email == student.email)
    return list((await db.scalars(stmt)).all())


@pytest.mark.parametrize("approver_role", [Role.RECEPTION_ADMIN, Role.SUPER_ADMIN])
@pytest.mark.parametrize(
    "lapsed",
    [
        {"status": S.EXPIRED},
        # Stored APPROVED, but verified_until has passed and the nightly sweep has not run yet.
        {"status": S.APPROVED},
    ],
    ids=["swept", "not-swept"],
)
async def test_an_expired_student_renews_and_is_approved_for_six_more_months(
    db_session: AsyncSession, client_as: ClientAs, approver_role: Role, lapsed: dict[str, Any]
) -> None:
    program = await make_program(db_session, name="BTech renewal")
    approver = await make_staff(db_session, role=approver_role)
    student = await _expired_student(db_session, program, **lapsed)
    me_client = client_as(student)

    before = (await me_client.get("/api/v1/me")).json()
    sent = await _resend_from_me(me_client)
    after = (await me_client.get("/api/v1/me")).json()

    assert before["verification_status"] == "EXPIRED"
    assert sent.status_code == 200, sent.text
    assert after["verification_status"] == "PENDING"
    assert after["onboarding_complete"] is True
    assert after["program"] == {"id": program.id, "name": "BTech renewal"}
    assert after["admission_year"] == 2024

    staff = client_as(approver)
    queue = (await staff.get("/api/v1/admin/users", params={"q": student.email})).json()
    (item,) = queue["items"]
    assert item["id"] == str(student.id)
    assert item["verification_status"] == "PENDING"
    assert item["proposed_verified_until"] == "2027-06-12"

    approved = await staff.patch(
        f"/api/v1/admin/users/{student.id}/status",
        json={
            "status": "APPROVED",
            "verified_until": None,
            "expected_status": "PENDING",
            "expected_id_card_uploaded_at": item["id_card_uploaded_at"],
        },
    )

    assert approved.status_code == 200, approved.text
    assert approved.json()["verification_status"] == "APPROVED"
    assert approved.json()["verified_until"] == "2027-06-12"
    await db_session.refresh(student)
    assert student.verification_status == S.APPROVED
    assert student.verified_until == date(2027, 6, 12)
    assert student.approved_by == approver.id
    # A new reminder is due before the new date.
    assert student.expiry_reminder_sent_at is None
    assert_can_book(student, date(2027, 6, 12), today=TODAY)
    (audit,) = [
        row for row in await _audits(db_session, student) if row.action_type == "ID_APPROVED"
    ]
    assert audit.details["before"]["verification_status"] == "PENDING"
    assert audit.details["after"]["verified_until"] == "2027-06-12"
    assert audit.details["source"] == "validity_months"
    assert [email.template for email in await _emails(db_session, student)] == [
        "VERIFICATION_APPROVED"
    ]
    me = (await me_client.get("/api/v1/me")).json()
    assert (me["verification_status"], me["verified_until"]) == ("APPROVED", "2027-06-12")


async def test_a_renewed_student_lapses_again_after_the_new_date(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    program = await make_program(db_session)
    approver = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    student = await _expired_student(db_session, program)
    assert (await _resend_from_me(client_as(student))).status_code == 200
    resp = await client_as(approver).patch(
        f"/api/v1/admin/users/{student.id}/status", json={"status": "APPROVED"}
    )
    assert resp.status_code == 200, resp.text

    frozen_time("2027-06-12T23:59:00+05:30")
    last_day = (await client_as(student).get("/api/v1/me")).json()
    frozen_time("2027-06-13T00:00:30+05:30")
    next_day = (await client_as(student).get("/api/v1/me")).json()

    assert last_day["verification_status"] == "APPROVED"
    assert next_day["verification_status"] == "EXPIRED"


@pytest.mark.parametrize("role", [Role.VIEW_ONLY, Role.STUDENT])
async def test_only_an_id_approver_can_re_approve(
    db_session: AsyncSession, client_as: ClientAs, role: Role
) -> None:
    program = await make_program(db_session)
    student = await _expired_student(db_session, program)
    assert (await _resend_from_me(client_as(student))).status_code == 200
    caller = (
        await make_student(db_session)
        if role == Role.STUDENT
        else await make_staff(db_session, role=role)
    )

    resp = await client_as(caller).patch(
        f"/api/v1/admin/users/{student.id}/status", json={"status": "APPROVED"}
    )

    assert resp.status_code == 403
    await db_session.refresh(student)
    assert student.verification_status == S.PENDING


async def test_a_reception_admin_outside_id_approver_roles_cannot_re_approve(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, id_approver_roles=["super_admin"])
    program = await make_program(db_session)
    student = await _expired_student(db_session, program)
    assert (await _resend_from_me(client_as(student))).status_code == 200
    reception = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    super_admin = await make_staff(db_session, role=Role.SUPER_ADMIN)

    refused = await client_as(reception).patch(
        f"/api/v1/admin/users/{student.id}/status", json={"status": "APPROVED"}
    )
    approved = await client_as(super_admin).patch(
        f"/api/v1/admin/users/{student.id}/status", json={"status": "APPROVED"}
    )

    assert refused.status_code == 403
    assert approved.status_code == 200, approved.text


async def test_a_pre_filled_programme_that_was_closed_must_be_changed(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """The pre-filled programme is re-checked: a closed one is refused and nothing changes."""
    closed = await make_program(db_session, is_active=False)
    open_programme = await make_program(db_session)
    student = await _expired_student(db_session, closed)
    client = client_as(student)

    refused = await _resend_from_me(client)
    await db_session.refresh(student)
    status_after_refusal = student.verification_status
    picked = await client.post(
        ONBOARDING,
        data={"program_id": str(open_programme.id), "admission_year": "2024", "consent": "true"},
        files=_photos(),
    )

    assert refused.status_code == 400
    assert refused.json()["error_code"] == "INVALID_ONBOARDING"
    assert status_after_refusal == S.EXPIRED
    assert picked.status_code == 200, picked.text
    assert picked.json()["verification_status"] == "PENDING"
    assert picked.json()["program"] == {"id": open_programme.id, "name": open_programme.name}


async def test_the_approver_can_still_pick_a_one_off_date_at_renewal(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    program = await make_program(db_session)
    approver = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    student = await _expired_student(db_session, program)
    assert (await _resend_from_me(client_as(student))).status_code == 200

    resp = await client_as(approver).patch(
        f"/api/v1/admin/users/{student.id}/status",
        json={"status": "APPROVED", "verified_until": "2027-01-31"},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["verified_until"] == "2027-01-31"
    (audit,) = [
        row for row in await _audits(db_session, student) if row.action_type == "ID_APPROVED"
    ]
    assert audit.details["source"] == "manual"
