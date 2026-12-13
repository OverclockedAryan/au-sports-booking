"""Integration tests for ``/api/v1/admin/staff`` (#68)."""

import logging
import uuid
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.google import get_google_verifier
from app.core.config import AppConfig
from app.core.time import now_utc, today_ist
from app.models import AuditLog, User
from app.models.enums import AuditAction, AuditTarget, BookingStatus, Role, VerificationStatus
from app.services.audit import record_audit
from tests.conftest import TEST_BASE_URL, ClientAs
from tests.factories import make_booking, make_settings, make_staff, make_student, make_venue
from tests.fake_google import GOOGLE_PATH, FakeGoogleVerifier, au_identity

pytestmark = pytest.mark.db

STAFF_PATH = "/api/v1/admin/staff"


def _staff_url(user: User | uuid.UUID) -> str:
    user_id = user.id if isinstance(user, User) else user
    return f"{STAFF_PATH}/{user_id}"


async def _audits_for(db: AsyncSession, target_id: uuid.UUID) -> list[AuditLog]:
    stmt = (
        select(AuditLog)
        .where(AuditLog.target_id == str(target_id))
        .order_by(AuditLog.created_at.asc(), AuditLog.id.asc())
    )
    return list((await db.scalars(stmt)).all())


async def _all_audits(db: AsyncSession) -> list[AuditLog]:
    return list((await db.scalars(select(AuditLog).order_by(AuditLog.created_at.asc()))).all())


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


# --- GET /api/v1/admin/staff ----------------------------------------------------------------


async def test_list_staff_orders_by_role_then_name_and_marks_flags(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(
        db_session,
        role=Role.SUPER_ADMIN,
        full_name="Sonia Mehta",
        email="sonia.m@ahduni.edu.in",
    )
    pending_sa = await make_staff(
        db_session,
        role=Role.SUPER_ADMIN,
        signed_in=False,
        email="alpha.sa@ahduni.edu.in",
    )
    ra_b = await make_staff(
        db_session,
        role=Role.RECEPTION_ADMIN,
        full_name="Zoya Khan",
        email="zoya.k@ahduni.edu.in",
    )
    ra_a = await make_staff(
        db_session,
        role=Role.RECEPTION_ADMIN,
        full_name="aman Patel",
        email="aman.p@ahduni.edu.in",
    )
    vo_pending_b = await make_staff(
        db_session,
        role=Role.VIEW_ONLY,
        signed_in=False,
        email="b.vo@ahduni.edu.in",
    )
    vo_pending_a = await make_staff(
        db_session,
        role=Role.VIEW_ONLY,
        signed_in=False,
        email="a.vo@ahduni.edu.in",
    )
    vo_named = await make_staff(
        db_session,
        role=Role.VIEW_ONLY,
        full_name="Meera Joshi",
        email="meera.j@ahduni.edu.in",
    )
    await make_student(db_session)

    resp = await client_as(actor).get(STAFF_PATH)

    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    items = resp.json()["items"]
    assert [item["id"] for item in items] == [
        str(actor.id),
        str(pending_sa.id),
        str(ra_a.id),
        str(ra_b.id),
        str(vo_named.id),
        str(vo_pending_a.id),
        str(vo_pending_b.id),
    ]
    sonia = items[0]
    assert sonia["email"] == "sonia.m@ahduni.edu.in"
    assert sonia["full_name"] == "Sonia Mehta"
    assert sonia["role"] == "super_admin"
    assert sonia["pending_first_sign_in"] is False
    assert sonia["is_self"] is True
    assert sonia["is_last_super_admin"] is True
    assert sonia["last_sign_in_at"].endswith("+05:30")
    assert sonia["created_at"].endswith("+05:30")

    pending_item = items[1]
    assert pending_item["pending_first_sign_in"] is True
    assert pending_item["is_self"] is False
    assert pending_item["is_last_super_admin"] is False
    assert pending_item["last_sign_in_at"] is None


async def test_is_last_super_admin_is_false_when_two_signed_in_exist(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    first = await make_staff(db_session, role=Role.SUPER_ADMIN, full_name="Alpha")
    second = await make_staff(db_session, role=Role.SUPER_ADMIN, full_name="Beta")

    resp = await client_as(first).get(STAFF_PATH)

    assert resp.status_code == 200
    assert [item["is_last_super_admin"] for item in resp.json()["items"]] == [False, False]
    assert [item["id"] for item in resp.json()["items"]] == [str(first.id), str(second.id)]


# --- POST /api/v1/admin/staff ---------------------------------------------------------------


async def test_add_staff_defaults_to_view_only_and_normalizes_email(
    db_session: AsyncSession, client_as: ClientAs, caplog: pytest.LogCaptureFixture
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    raw_email = "  Ravi.K@AhDuni.EDU.IN "

    with caplog.at_level(logging.DEBUG):
        resp = await client_as(actor).post(STAFF_PATH, json={"email": raw_email})

    assert resp.status_code == 201, resp.text
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["email"] == "ravi.k@ahduni.edu.in"
    assert body["full_name"] is None
    assert body["role"] == "view_only"
    assert body["last_sign_in_at"] is None
    assert body["pending_first_sign_in"] is True
    assert body["is_self"] is False
    assert body["is_last_super_admin"] is False

    created = await db_session.get(User, uuid.UUID(body["id"]))
    assert created is not None
    assert created.role == Role.VIEW_ONLY
    assert created.verification_status == VerificationStatus.APPROVED
    assert created.verified_until is None

    audits = await _audits_for(db_session, created.id)
    assert len(audits) == 1
    assert audits[0].action_type == AuditAction.STAFF_ADDED.value
    assert audits[0].target_type == AuditTarget.USER.value
    assert audits[0].actor_id == actor.id
    assert audits[0].details["before"] is None
    assert audits[0].details["after"] == {
        "email": "ravi.k@ahduni.edu.in",
        "role": "view_only",
    }
    assert "ravi.k@ahduni.edu.in" not in caplog.text.lower()


async def test_pre_created_staff_keeps_role_on_first_google_sign_in(
    test_app: FastAPI, db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    resp = await client_as(actor).post(
        STAFF_PATH, json={"email": "coach.n@ahduni.edu.in", "role": "reception_admin"}
    )
    assert resp.status_code == 201
    staff_id = uuid.UUID(resp.json()["id"])

    fake = FakeGoogleVerifier(au_identity(email="Coach.N@AhDuni.EDU.IN", name="Coach Nayan"))
    test_app.dependency_overrides[get_google_verifier] = lambda: fake
    config: AppConfig = test_app.state.config

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app),
        base_url=TEST_BASE_URL,
        headers={"Origin": config.CORS_ORIGINS[0]},
    ) as anon_client:
        login = await anon_client.post(GOOGLE_PATH, json={"id_token": "header.payload.sig"})

    assert login.status_code == 200, login.text
    me = login.json()
    assert me["id"] == str(staff_id)
    assert me["full_name"] == "Coach Nayan"
    assert me["role"] == "reception_admin"
    assert me["verification_status"] == "APPROVED"
    assert me["verified_until"] is None
    assert me["onboarding_complete"] is True
    assert "manage_bookings" in me["permissions"]

    refreshed = await client_as(actor).get(STAFF_PATH)
    row = next(item for item in refreshed.json()["items"] if item["id"] == str(staff_id))
    assert row["pending_first_sign_in"] is False
    assert row["full_name"] == "Coach Nayan"


@pytest.mark.parametrize(
    "email",
    [
        "outsider@gmail.com",
        "sub@dept.ahduni.edu.in",
        "evil@ahduni.edu.in.attacker.com",
    ],
)
async def test_add_staff_rejects_non_au_email_with_domain_restricted(
    db_session: AsyncSession, client_as: ClientAs, email: str
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)

    resp = await client_as(actor).post(STAFF_PATH, json={"email": email})

    assert resp.status_code == 403
    assert resp.json()["error_code"] == "DOMAIN_RESTRICTED"
    assert await _all_audits(db_session) == []


async def test_add_staff_rejects_malformed_email_with_validation_error(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)

    resp = await client_as(actor).post(STAFF_PATH, json={"email": "not-an-email"})

    assert resp.status_code == 422
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    assert await _all_audits(db_session) == []


async def test_add_staff_rejects_existing_staff_with_already_staff(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    existing = await make_staff(
        db_session, role=Role.VIEW_ONLY, email="existing.staff@ahduni.edu.in"
    )

    resp = await client_as(actor).post(
        STAFF_PATH, json={"email": "Existing.Staff@AhDuni.edu.in", "role": "reception_admin"}
    )

    assert resp.status_code == 409
    assert resp.json()["error_code"] == "ALREADY_STAFF"
    await db_session.refresh(existing)
    assert existing.role == Role.VIEW_ONLY
    assert await _all_audits(db_session) == []


async def test_add_staff_promotes_existing_student_clears_expiry_and_keeps_bookings(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    student = await make_student(
        db_session,
        status=VerificationStatus.APPROVED,
        verified_until=today_ist() + timedelta(days=90),
        expiry_reminder_sent_at=now_utc(),
        email="former.student@ahduni.edu.in",
    )
    court = await make_venue(db_session)
    booking = await make_booking(
        db_session, student, court, datetime(2026, 12, 20, 17, 0, tzinfo=UTC)
    )

    resp = await client_as(actor).post(
        STAFF_PATH, json={"email": student.email, "role": "reception_admin"}
    )

    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["id"] == str(student.id)
    assert body["role"] == "reception_admin"
    assert body["pending_first_sign_in"] is False

    await db_session.refresh(student)
    await db_session.refresh(booking)
    assert student.role == Role.RECEPTION_ADMIN
    assert student.verification_status == VerificationStatus.APPROVED
    assert student.verified_until is None
    assert student.expiry_reminder_sent_at is None
    assert booking.status == BookingStatus.CONFIRMED

    audits = await _audits_for(db_session, student.id)
    assert len(audits) == 1
    assert audits[0].action_type == AuditAction.STAFF_ADDED.value
    assert audits[0].details["before"] == {"role": "student"}
    assert audits[0].details["after"] == {
        "email": student.email,
        "role": "reception_admin",
    }


# --- PATCH /api/v1/admin/staff/{id} ---------------------------------------------------------


async def test_change_staff_role_updates_role_writes_audit_and_applies_immediately(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    target = await make_staff(db_session, role=Role.VIEW_ONLY)

    before_me = await client_as(target).get("/api/v1/me")
    assert "manage_bookings" not in before_me.json()["permissions"]

    resp = await client_as(actor).patch(_staff_url(target), json={"role": "reception_admin"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["role"] == "reception_admin"

    after_me = await client_as(target).get("/api/v1/me")
    assert after_me.json()["role"] == "reception_admin"
    assert "manage_bookings" in after_me.json()["permissions"]

    audits = await _audits_for(db_session, target.id)
    assert len(audits) == 1
    assert audits[0].action_type == AuditAction.STAFF_ROLE_CHANGED.value
    assert audits[0].details["before"] == {"role": "view_only"}
    assert audits[0].details["after"] == {"role": "reception_admin"}


async def test_change_staff_role_same_role_is_noop_without_audit(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    target = await make_staff(db_session, role=Role.RECEPTION_ADMIN)

    resp = await client_as(actor).patch(_staff_url(target), json={"role": "reception_admin"})

    assert resp.status_code == 200
    assert resp.json()["role"] == "reception_admin"
    assert await _audits_for(db_session, target.id) == []


async def test_change_staff_role_404_for_student_and_unknown_id(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    student = await make_student(db_session)

    for target_id in (student.id, uuid.uuid4()):
        resp = await client_as(actor).patch(_staff_url(target_id), json={"role": "view_only"})
        assert resp.status_code == 404
        assert resp.json()["error_code"] == "NOT_FOUND"


async def test_change_staff_role_refuses_student_role_with_validation_error(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    target = await make_staff(db_session, role=Role.VIEW_ONLY)

    resp = await client_as(actor).patch(_staff_url(target), json={"role": "student"})

    assert resp.status_code == 422
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


# --- Last Super admin protection ------------------------------------------------------------


async def test_last_signed_in_super_admin_cannot_demote_or_remove_self(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    # A second Super admin who has never signed in does NOT satisfy the requirement.
    pending_sa = await make_staff(db_session, role=Role.SUPER_ADMIN, signed_in=False)

    demote = await client_as(actor).patch(_staff_url(actor), json={"role": "view_only"})
    remove = await client_as(actor).delete(_staff_url(actor))

    assert demote.status_code == 409
    assert demote.json()["error_code"] == "LAST_SUPER_ADMIN"
    assert remove.status_code == 409
    assert remove.json()["error_code"] == "LAST_SUPER_ADMIN"
    assert await _all_audits(db_session) == []

    # Demoting or removing the pending Super admin IS allowed because the signed-in one remains.
    demote_pending = await client_as(actor).patch(
        _staff_url(pending_sa), json={"role": "view_only"}
    )
    assert demote_pending.status_code == 200


async def test_super_admin_can_demote_or_remove_self_when_second_signed_in_exists(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    first = await make_staff(db_session, role=Role.SUPER_ADMIN)
    second = await make_staff(db_session, role=Role.SUPER_ADMIN)

    demote = await client_as(first).patch(_staff_url(first), json={"role": "reception_admin"})
    assert demote.status_code == 200
    assert demote.json()["role"] == "reception_admin"

    # Now second is the last signed-in Super admin, so second cannot remove self.
    blocked = await client_as(second).delete(_staff_url(second))
    assert blocked.status_code == 409
    assert blocked.json()["error_code"] == "LAST_SUPER_ADMIN"


# --- DELETE /api/v1/admin/staff/{id} --------------------------------------------------------


async def test_delete_unused_pre_created_row_deletes_from_users(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    pending = await make_staff(db_session, role=Role.VIEW_ONLY, signed_in=False)
    pending_email = pending.email

    resp = await client_as(actor).delete(_staff_url(pending))

    assert resp.status_code == 204
    assert resp.content == b""
    db_session.expire_all()
    assert await db_session.get(User, pending.id) is None

    audits = await _audits_for(db_session, pending.id)
    assert len(audits) == 1
    assert audits[0].action_type == AuditAction.STAFF_REMOVED.value
    assert audits[0].details["before"] == {"role": "view_only"}
    assert audits[0].details["deleted"] is True
    # The row is gone, so the Activity log label is stored with the audit row (#71).
    assert audits[0].details["target_label"] == pending_email


async def test_delete_referenced_pre_created_row_reverts_instead_of_deleting(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    pending_with_ref = await make_staff(db_session, role=Role.RECEPTION_ADMIN, signed_in=False)
    student = await make_student(db_session, status=VerificationStatus.PENDING)
    await record_audit(
        db_session,
        actor=pending_with_ref,
        action=AuditAction.ID_APPROVED,
        target_type=AuditTarget.USER,
        target_id=student.id,
    )
    await db_session.flush()

    resp = await client_as(actor).delete(_staff_url(pending_with_ref))

    assert resp.status_code == 204
    await db_session.refresh(pending_with_ref)
    assert pending_with_ref.role == Role.STUDENT
    assert pending_with_ref.verification_status == VerificationStatus.PENDING
    assert pending_with_ref.verified_until is None
    assert pending_with_ref.expiry_reminder_sent_at is None


async def test_delete_signed_in_staff_reverts_to_pending_student_and_takes_effect_immediately(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    signed_in_staff = await make_staff(db_session, role=Role.RECEPTION_ADMIN, signed_in=True)

    resp = await client_as(actor).delete(_staff_url(signed_in_staff))

    assert resp.status_code == 204
    await db_session.refresh(signed_in_staff)
    assert signed_in_staff.role == Role.STUDENT
    assert signed_in_staff.verification_status == VerificationStatus.PENDING
    assert signed_in_staff.verified_until is None
    assert signed_in_staff.expiry_reminder_sent_at is None

    # No ID photos on file -> excluded from ID checks queue, and /admin returns 403 FORBIDDEN.
    admin_check = await client_as(signed_in_staff).get("/api/v1/admin/users")
    assert admin_check.status_code == 403
    assert admin_check.json()["error_code"] == "FORBIDDEN"

    me = await client_as(signed_in_staff).get("/api/v1/me")
    assert me.json()["role"] == "student"
    assert me.json()["verification_status"] == "PENDING"
    assert me.json()["onboarding_complete"] is False
    assert me.json()["permissions"] == []

    queue = await client_as(actor).get("/api/v1/admin/users?status=PENDING")
    assert all(item["id"] != str(signed_in_staff.id) for item in queue.json()["items"])

    audits = await _audits_for(db_session, signed_in_staff.id)
    assert len(audits) == 1
    assert audits[0].action_type == AuditAction.STAFF_REMOVED.value
    assert audits[0].details["before"] == {"role": "reception_admin"}
    assert audits[0].details["after"] == {"role": "student"}


async def test_former_student_with_photos_and_expiry_round_trips_into_pending_queue(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    student = await make_student(
        db_session,
        status=VerificationStatus.APPROVED,
        verified_until=date(2027, 6, 1),
        expiry_reminder_sent_at=now_utc(),
        with_id_card=True,
    )

    add_resp = await client_as(actor).post(
        STAFF_PATH, json={"email": student.email, "role": "reception_admin"}
    )
    assert add_resp.status_code == 201

    del_resp = await client_as(actor).delete(_staff_url(student))
    assert del_resp.status_code == 204

    await db_session.refresh(student)
    assert student.role == Role.STUDENT
    assert student.verification_status == VerificationStatus.PENDING
    assert student.verified_until is None
    assert student.expiry_reminder_sent_at is None
    assert student.onboarding_complete is True

    queue = await client_as(actor).get("/api/v1/admin/users?status=PENDING")
    assert any(item["id"] == str(student.id) for item in queue.json()["items"])


async def test_delete_staff_404_for_student_and_unknown_id(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session, role=Role.SUPER_ADMIN)
    student = await make_student(db_session)

    for target_id in (student.id, uuid.uuid4()):
        resp = await client_as(actor).delete(_staff_url(target_id))
        assert resp.status_code == 404
        assert resp.json()["error_code"] == "NOT_FOUND"
