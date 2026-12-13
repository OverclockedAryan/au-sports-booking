"""GET /api/v1/me against PostgreSQL: per-role bodies, live permissions and settings, 401 (#26).

Expected permissions are written by hand from the permissions.md §4 matrix (default
``id_approver_roles`` = super_admin + reception_admin), never imported from app code.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import today_ist
from app.models.enums import RejectionCode, Role, VerificationStatus
from app.models.program import Program
from app.storage.id_cards import new_relative_path
from tests.conftest import TEST_BASE_URL, ClientAs, MakeUser

pytestmark = pytest.mark.db

ME_PATH = "/api/v1/me"

DEFAULT_SETTINGS = {
    "opening_time": "08:00",
    "closing_time": "20:00",
    "slot_duration_mins": 60,
    "block_granularity_mins": 15,
    "max_block_series_days": 183,
    "quota_scope": "per_sport",
    "max_courts_per_day": None,
    "enable_self_cancellation": True,
    "self_cancel_cutoff_mins": 30,
    "advance_booking_days": 0,
    "no_show_after_mins": 10,
    "default_daily_quota": 1,
    "walk_in_cutoff_mins": 15,
    "verification_validity_months": 6,
}

# permissions.md §4, effective matrix with the default id_approver_roles; sorted, as sent.
STAFF_PERMISSIONS = {
    Role.SUPER_ADMIN: [
        "block_courts",
        "delete_id_photos",
        "manage_bookings",
        "manage_setup",
        "manage_staff",
        "review_ids",
        "view_audit_log",
        "view_bookings",
        "view_dashboard",
        "view_history",
    ],
    Role.RECEPTION_ADMIN: [
        "block_courts",
        "manage_bookings",
        "review_ids",
        "view_bookings",
        "view_dashboard",
        "view_history",
    ],
    Role.VIEW_ONLY: ["view_bookings", "view_dashboard", "view_history"],
}

CONSENTED_AT = datetime(2026, 8, 1, 4, 30, tzinfo=UTC)
VERIFIED_UNTIL = today_ist() + timedelta(days=90)


@pytest.fixture(autouse=True)
async def _default_settings(db_session: AsyncSession) -> None:
    """The ``system_settings`` row with its documented defaults."""
    await db_session.execute(text("INSERT INTO system_settings (id) VALUES (1)"))


@pytest.fixture
async def program(db_session: AsyncSession) -> Program:
    program = Program(name="BTech")
    db_session.add(program)
    await db_session.flush()
    return program


def _onboarded(program: Program) -> dict[str, Any]:
    """Columns of a student who finished onboarding (programme, year, consent, both photos)."""
    return {
        "program_id": program.id,
        "admission_year": 2024,
        "id_card_consent_at": CONSENTED_AT,
        "id_card_uploaded_at": CONSENTED_AT,
        "id_card_front_path": new_relative_path(),
        "id_card_back_path": new_relative_path(),
    }


async def _get_me(client: httpx.AsyncClient) -> dict[str, Any]:
    resp = await client.get(ME_PATH)
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    body: dict[str, Any] = resp.json()
    return body


async def test_new_student_is_pending_and_not_onboarded(
    make_user: MakeUser, client_as: ClientAs
) -> None:
    user = await make_user(full_name="Aarav Patel")

    body = await _get_me(client_as(user))

    assert body == {
        "id": str(user.id),
        "email": user.email,
        "full_name": "Aarav Patel",
        "role": "student",
        "verification_status": "PENDING",
        "verified_until": None,
        "program": None,
        "admission_year": None,
        "onboarding_complete": False,
        "id_card_uploaded_at": None,
        "rejection": None,
        "permissions": [],
        "settings": DEFAULT_SETTINGS,
    }


async def test_pending_student_who_finished_onboarding(
    make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    user = await make_user(**_onboarded(program))

    body = await _get_me(client_as(user))

    assert body["verification_status"] == "PENDING"
    assert body["verified_until"] is None
    assert body["program"] == {"id": program.id, "name": "BTech"}
    assert body["admission_year"] == 2024
    assert body["onboarding_complete"] is True
    assert body["permissions"] == []


async def test_approved_student(make_user: MakeUser, client_as: ClientAs, program: Program) -> None:
    user = await make_user(
        verification_status=VerificationStatus.APPROVED,
        verified_until=VERIFIED_UNTIL,
        full_name="Aarav Patel",
        **_onboarded(program),
    )

    body = await _get_me(client_as(user))

    assert body == {
        "id": str(user.id),
        "email": user.email,
        "full_name": "Aarav Patel",
        "role": "student",
        "verification_status": "APPROVED",
        "verified_until": VERIFIED_UNTIL.isoformat(),
        "program": {"id": program.id, "name": "BTech"},
        "admission_year": 2024,
        "onboarding_complete": True,
        # 04:30 UTC is 10:00 in IST.
        "id_card_uploaded_at": "2026-08-01T10:00:00+05:30",
        "rejection": None,
        "permissions": [],
        "settings": DEFAULT_SETTINGS,
    }


async def test_id_card_paths_are_never_sent(
    make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    columns = _onboarded(program)
    user = await make_user(**columns)

    resp = await client_as(user).get(ME_PATH)

    assert resp.status_code == 200
    for path in (columns["id_card_front_path"], columns["id_card_back_path"]):
        assert path.split("/")[1] not in resp.text


@pytest.mark.parametrize(
    "missing",
    [
        {"program_id": None},
        {"admission_year": None},
        {"id_card_front_path": None, "id_card_back_path": None, "id_card_uploaded_at": None},
        {
            "id_card_consent_at": None,
            "id_card_front_path": None,
            "id_card_back_path": None,
            "id_card_uploaded_at": None,
        },
    ],
    ids=["no-programme", "no-admission-year", "no-photos", "no-consent"],
)
async def test_onboarding_is_incomplete_while_anything_is_missing(
    make_user: MakeUser, client_as: ClientAs, program: Program, missing: dict[str, None]
) -> None:
    user = await make_user(**{**_onboarded(program), **missing})

    body = await _get_me(client_as(user))

    assert body["onboarding_complete"] is False


async def test_a_deactivated_programme_is_still_shown(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    user = await make_user(**_onboarded(program))
    program.is_active = False
    await db_session.flush()

    body = await _get_me(client_as(user))

    assert body["program"] == {"id": program.id, "name": "BTech"}


async def test_a_programme_change_shows_on_the_next_call(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    client = client_as(await make_user(**_onboarded(program)))
    assert (await _get_me(client))["program"]["name"] == "BTech"

    # The session already holds the Program row; the next call must still read the new values.
    await db_session.execute(
        text("UPDATE programs SET name = 'B.Tech' WHERE id = :id"),
        {"id": program.id},
    )

    assert (await _get_me(client))["program"] == {"id": program.id, "name": "B.Tech"}


@pytest.mark.parametrize("role", [Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY])
async def test_staff_get_their_permissions_and_never_onboard(
    make_user: MakeUser, client_as: ClientAs, role: Role
) -> None:
    user = await make_user(role=role, full_name="Sonia Mehta")

    body = await _get_me(client_as(user))

    assert body == {
        "id": str(user.id),
        "email": user.email,
        "full_name": "Sonia Mehta",
        "role": role.value,
        "verification_status": "APPROVED",
        "verified_until": None,
        "program": None,
        "admission_year": None,
        "onboarding_complete": True,
        "id_card_uploaded_at": None,
        "rejection": None,
        "permissions": STAFF_PERMISSIONS[role],
        "settings": DEFAULT_SETTINGS,
    }


async def test_a_promoted_student_keeps_programme_and_year_as_stored(
    make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    # Adding staff by an email that is already a student changes that row's role (database.md),
    # so the student columns stay. Staff still never expire and never onboard.
    columns = _onboarded(program)
    user = await make_user(role=Role.RECEPTION_ADMIN, **columns)

    resp = await client_as(user).get(ME_PATH)

    assert resp.status_code == 200
    body = resp.json()
    assert body["role"] == "reception_admin"
    assert body["program"] == {"id": program.id, "name": "BTech"}
    assert body["admission_year"] == 2024
    assert body["verified_until"] is None
    assert body["onboarding_complete"] is True
    # Student fields are null for staff, even on a row that was a student.
    assert body["id_card_uploaded_at"] is None
    assert body["rejection"] is None
    assert body["permissions"] == STAFF_PERMISSIONS[Role.RECEPTION_ADMIN]
    for path in (columns["id_card_front_path"], columns["id_card_back_path"]):
        assert path.split("/")[1] not in resp.text


async def test_reception_admin_loses_review_ids_on_the_next_request(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs
) -> None:
    reception = client_as(await make_user(role=Role.RECEPTION_ADMIN))
    super_admin = client_as(await make_user(role=Role.SUPER_ADMIN))
    assert "review_ids" in (await _get_me(reception))["permissions"]

    await db_session.execute(
        text("UPDATE system_settings SET id_approver_roles = '{super_admin}' WHERE id = 1")
    )

    assert (await _get_me(reception))["permissions"] == [
        "block_courts",
        "manage_bookings",
        "view_bookings",
        "view_dashboard",
        "view_history",
    ]
    # A Super admin always keeps ID checks.
    assert (await _get_me(super_admin))["permissions"] == STAFF_PERMISSIONS[Role.SUPER_ADMIN]


async def test_a_settings_change_shows_on_the_next_call(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs
) -> None:
    client = client_as(await make_user())
    assert (await _get_me(client))["settings"] == DEFAULT_SETTINGS

    await db_session.execute(
        text(
            "UPDATE system_settings SET opening_time = '07:30', closing_time = '21:15', "
            "slot_duration_mins = 45, block_granularity_mins = 30, max_block_series_days = 90, "
            "quota_scope = 'per_court', max_courts_per_day = 2, enable_self_cancellation = false, "
            "self_cancel_cutoff_mins = 0, advance_booking_days = 1, no_show_after_mins = 5, "
            "default_daily_quota = 3, walk_in_cutoff_mins = 20, "
            "verification_validity_months = 12 WHERE id = 1"
        )
    )

    assert (await _get_me(client))["settings"] == {
        "opening_time": "07:30",
        "closing_time": "21:15",
        "slot_duration_mins": 45,
        "block_granularity_mins": 30,
        "max_block_series_days": 90,
        "quota_scope": "per_court",
        "max_courts_per_day": 2,
        "enable_self_cancellation": False,
        "self_cancel_cutoff_mins": 0,
        "advance_booking_days": 1,
        "no_show_after_mins": 5,
        "default_daily_quota": 3,
        "walk_in_cutoff_mins": 20,
        "verification_validity_months": 12,
    }


async def test_a_role_change_shows_on_the_next_call(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs
) -> None:
    # Removing a staff member sets them back to student / PENDING in one UPDATE (database.md).
    user = await make_user(role=Role.VIEW_ONLY)
    client = client_as(user)
    assert (await _get_me(client))["role"] == "view_only"

    await db_session.execute(
        text("UPDATE users SET role = 'student', verification_status = 'PENDING' WHERE id = :id"),
        {"id": user.id},
    )

    body = await _get_me(client)
    assert (body["role"], body["verification_status"]) == ("student", "PENDING")
    assert body["permissions"] == []
    assert body["onboarding_complete"] is False


async def test_without_a_session_it_is_unauthenticated(test_app: FastAPI) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app), base_url=TEST_BASE_URL
    ) as client:
        resp = await client.get(ME_PATH)

    assert resp.status_code == 401
    assert resp.json() == {
        "error_code": "UNAUTHENTICATED",
        "message": "Your session has ended. Please sign in again.",
    }
    assert resp.headers["cache-control"] == "no-store"


# --- Verification state (#37) -----------------------------------------------------------------


async def test_a_revoked_student_sees_the_rejection_and_nobody_else_does(
    make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    approver = await make_user(role=Role.RECEPTION_ADMIN, full_name="Sonia Mehta")
    student = await make_user(
        verification_status=VerificationStatus.REVOKED,
        rejection_code=RejectionCode.OTHER,
        rejection_message="<b>Please</b> send both sides.",
        rejected_at=datetime(2026, 12, 11, 9, 32, tzinfo=UTC),
        rejected_by=approver.id,
        **_onboarded(program),
    )

    body = await _get_me(client_as(student))

    # 09:32 UTC is 15:02 in IST; the message is returned exactly as stored, as plain text.
    assert body["verification_status"] == "REVOKED"
    assert body["rejection"] == {
        "reason_code": "OTHER",
        "message": "<b>Please</b> send both sides.",
        "rejected_at": "2026-12-11T15:02:00+05:30",
    }
    assert "Sonia" not in str(body) and str(approver.id) not in str(body)
    assert (await _get_me(client_as(approver)))["rejection"] is None


async def test_a_revoked_student_without_a_stored_message_gets_the_default_for_the_reason(
    make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    student = await make_user(
        verification_status=VerificationStatus.REVOKED,
        rejection_code=RejectionCode.PHOTO_UNCLEAR,
        rejected_at=CONSENTED_AT,
        **_onboarded(program),
    )

    body = await _get_me(client_as(student))

    assert body["rejection"]["reason_code"] == "PHOTO_UNCLEAR"
    assert body["rejection"]["message"] == (
        "Your photo is blurry or too dark. Please retake it in good light."
    )


@pytest.mark.parametrize(
    "status",
    [VerificationStatus.PENDING, VerificationStatus.APPROVED, VerificationStatus.EXPIRED],
)
async def test_the_rejection_is_null_unless_the_student_is_revoked(
    make_user: MakeUser, client_as: ClientAs, program: Program, status: VerificationStatus
) -> None:
    # An older rejection still on the row (a re-upload returns to PENDING) is not shown.
    student = await make_user(
        verification_status=status,
        rejection_code=RejectionCode.NAME_MISMATCH,
        rejection_message="Name does not match.",
        rejected_at=CONSENTED_AT,
        **_onboarded(program),
    )

    body = await _get_me(client_as(student))

    assert body["verification_status"] == status.value
    assert body["rejection"] is None


async def test_an_approved_student_past_verified_until_reads_expired_before_the_sweep(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    yesterday = today_ist() - timedelta(days=1)
    student = await make_user(
        verification_status=VerificationStatus.APPROVED,
        verified_until=yesterday,
        **_onboarded(program),
    )

    body = await _get_me(client_as(student))

    assert body["verification_status"] == "EXPIRED"
    assert body["verified_until"] == yesterday.isoformat()
    # The stored status is untouched: only the nightly job writes EXPIRED.
    stored = await db_session.scalar(
        text("SELECT verification_status FROM users WHERE id = :id"), {"id": student.id}
    )
    assert stored == "APPROVED"


async def test_verified_until_today_is_still_approved(
    make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    student = await make_user(
        verification_status=VerificationStatus.APPROVED,
        verified_until=today_ist(),
        **_onboarded(program),
    )

    assert (await _get_me(client_as(student)))["verification_status"] == "APPROVED"


@pytest.mark.parametrize("months", [1, 60])
@pytest.mark.parametrize(
    "role", [Role.STUDENT, Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY]
)
async def test_every_role_reads_the_renewal_period(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs, role: Role, months: int
) -> None:
    """Student copy ("renew every N months") follows Booking rules (#148, PR #185 decision 1)."""
    await db_session.execute(
        text("UPDATE system_settings SET verification_validity_months = :m WHERE id = 1"),
        {"m": months},
    )

    body = await _get_me(client_as(await make_user(role=role)))

    assert body["settings"]["verification_validity_months"] == months
