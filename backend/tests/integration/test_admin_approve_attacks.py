"""Adversarial bodies and time edges for ``PATCH /admin/users/{id}/status`` (approve, #39)."""

import uuid
from datetime import date
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, EmailOutbox, User
from app.models.enums import Role, VerificationStatus
from tests.conftest import ClientAs, FreezeTime
from tests.factories import make_settings, make_staff, make_student

pytestmark = pytest.mark.db

S = VerificationStatus


def _url(user_id: uuid.UUID | str) -> str:
    return f"/api/v1/admin/users/{user_id}/status"


async def _side_effects(db: AsyncSession, student: User) -> tuple[int, int]:
    audits = await db.scalars(select(AuditLog).where(AuditLog.target_id == str(student.id)))
    emails = await db.scalars(select(EmailOutbox).where(EmailOutbox.to_email == student.email))
    return len(list(audits)), len(list(emails))


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session, verification_validity_months=6)


@pytest.mark.parametrize(
    "body",
    [
        {"status": "approved"},
        {"status": True},
        {"status": ["APPROVED"]},
        {"status": None},
        {"status": "APPROVED", "expected_status": "pending"},
        {"status": "APPROVED", "expected_status": "DELETED"},
        {"status": "APPROVED", "expected_status": 1},
        {"status": "APPROVED", "verified_until": "2027-02-30"},
        {"status": "APPROVED", "verified_until": "27-01-01"},
        {"status": "APPROVED", "verified_until": "2027-01-01T10:30:00"},
        {"status": "APPROVED", "verified_until": True},
        {"status": "APPROVED", "verified_until": ["2027-01-01"]},
        {"status": "APPROVED", "verified_until": {"date": "2027-01-01"}},
        # Malformed or impossible dates never reach the date rule (#148): 422, not 400 or 500.
        {"status": "APPROVED", "verified_until": "10000-01-01"},
        {"status": "APPROVED", "verified_until": "+02027-01-01"},
        {"status": "APPROVED", "verified_until": "2027-13-01"},
        {"status": "APPROVED", "verified_until": "2027-02-29"},
        {"status": "APPROVED", "verified_until": "0000-01-01"},
        {"status": "APPROVED", "verified_until": "-2027-01-01"},
        {"status": "APPROVED", "verified_until": "2027-01-01\u0000"},
        # Fullwidth digits.
        {
            "status": "APPROVED",
            "verified_until": "\uff12\uff10\uff12\uff17-\uff10\uff11-\uff10\uff11",
        },
        {"status": "APPROVED", "verified_until": "9" * 400},
        {"status": "APPROVED", "verified_until": 99999999999999999999},
        {"status": "APPROVED", "verified_until": -1},
        {"status": "APPROVED", "verified_until": 1.5},
        {"status": "APPROVED", "approved_by": str(uuid.uuid4())},
        {"status": "APPROVED", "verification_status": "APPROVED"},
        ["APPROVED"],
        "APPROVED",
        None,
    ],
)
async def test_a_hostile_body_is_422_and_changes_nothing(
    db_session: AsyncSession, client_as: ClientAs, body: Any
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student.id), json=body)

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    await db_session.refresh(student)
    assert student.verification_status == S.PENDING
    assert await _side_effects(db_session, student) == (0, 0)


@pytest.mark.parametrize(
    ("content_type", "content"),
    [
        ("text/plain", b'{"status": "APPROVED"}'),
        ("application/json", b'{"status": "APPROVED"'),
        ("application/json", b""),
        ("application/x-www-form-urlencoded", b"status=APPROVED"),
    ],
)
async def test_a_body_that_is_not_a_json_object_is_422(
    db_session: AsyncSession, client_as: ClientAs, content_type: str, content: bytes
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(
        _url(student.id), content=content, headers={"Content-Type": content_type}
    )

    assert resp.status_code == 422, resp.text
    await db_session.refresh(student)
    assert student.verification_status == S.PENDING


async def test_a_duplicate_key_in_the_json_uses_the_last_value(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(
        _url(student.id),
        content=(
            b'{"status": "APPROVED", "expected_status": "PENDING", "expected_status": "REVOKED"}'
        ),
        headers={"Content-Type": "application/json"},
    )

    assert resp.status_code == 409  # the stale "REVOKED" won, so nothing was approved
    await db_session.refresh(student)
    assert student.verification_status == S.PENDING


@pytest.mark.parametrize(
    ("instant", "requested", "ok"),
    [
        # 00:10 IST on 12 Dec is still 11 Dec in UTC: "today" must be the IST date.
        ("2026-12-12T00:10:00+05:30", "2026-12-12", True),
        ("2026-12-12T00:10:00+05:30", "2026-12-11", False),
        # 23:50 IST on 11 Dec: 12 Dec is tomorrow, 11 Dec is still today.
        ("2026-12-11T23:50:00+05:30", "2026-12-11", True),
        ("2026-12-11T23:50:00+05:30", "2036-12-11", True),  # exactly ten years ahead
        ("2026-12-11T23:50:00+05:30", "2036-12-12", False),
    ],
)
async def test_the_manual_date_window_uses_the_ist_date(
    db_session: AsyncSession,
    client_as: ClientAs,
    frozen_time: FreezeTime,
    instant: str,
    requested: str,
    ok: bool,
) -> None:
    frozen_time(instant)
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(
        _url(student.id), json={"status": "APPROVED", "verified_until": requested}
    )

    if ok:
        assert resp.status_code == 200, resp.text
        assert resp.json()["verified_until"] == requested
    else:
        assert resp.status_code == 400, resp.text
        assert resp.json()["error_code"] == "VERIFICATION_EXPIRY_REQUIRED"
        assert await _side_effects(db_session, student) == (0, 0)


@pytest.mark.parametrize(
    ("instant", "expected"),
    [
        ("2026-08-31T12:00:00+05:30", date(2027, 2, 28)),  # end-of-month clamp
        ("2027-08-31T12:00:00+05:30", date(2028, 2, 29)),  # leap year
        ("2026-12-12T00:05:00+05:30", date(2027, 6, 12)),  # just after IST midnight
        # 00:10 IST on 1 Dec is 30 Nov in UTC; a UTC date would give 30 May.
        ("2026-12-01T00:10:00+05:30", date(2027, 6, 1)),
        ("2026-11-30T23:59:59+05:30", date(2027, 5, 30)),
        ("2028-02-29T09:00:00+05:30", date(2028, 8, 29)),  # leap day
        ("2026-03-31T09:00:00+05:30", date(2026, 9, 30)),  # 31 -> 30-day month
    ],
)
async def test_the_computed_date_is_six_months_from_the_ist_date(
    db_session: AsyncSession,
    client_as: ClientAs,
    frozen_time: FreezeTime,
    instant: str,
    expected: date,
) -> None:
    frozen_time(instant)
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student.id), json={"status": "APPROVED"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["verified_until"] == expected.isoformat()


async def test_a_student_cannot_be_approved_by_naming_a_staff_or_own_id(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    reception = await make_staff(db_session, role=Role.RECEPTION_ADMIN)

    for target in (admin.id, reception.id, uuid.UUID(int=0)):
        resp = await client_as(reception).patch(_url(target), json={"status": "APPROVED"})
        assert resp.status_code == 404
        assert resp.json()["error_code"] == "NOT_FOUND"


async def test_a_lapsed_approval_with_expected_status_approved_is_stale(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    frozen_time("2026-12-12T00:00:00+05:30")
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.APPROVED, verified_until=date(2026, 12, 11))

    stale = await client_as(admin).patch(
        _url(student.id), json={"status": "APPROVED", "expected_status": "APPROVED"}
    )
    renewed = await client_as(admin).patch(
        _url(student.id), json={"status": "APPROVED", "expected_status": "EXPIRED"}
    )

    assert stale.status_code == 409
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["verified_until"] == "2027-06-12"


async def test_approving_twice_in_a_row_is_one_approval(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    client = client_as(admin)

    first = await client.patch(_url(student.id), json={"status": "APPROVED"})
    replay = await client.patch(_url(student.id), json={"status": "APPROVED"})

    assert first.status_code == 200
    assert replay.status_code == 409
    assert replay.json()["error_code"] == "INVALID_STATUS_TRANSITION"
    assert await _side_effects(db_session, student) == (1, 1)


@pytest.mark.parametrize(
    ("months", "instant", "expected"),
    [
        (1, "2026-01-31T10:00:00+05:30", date(2026, 2, 28)),
        (1, "2028-01-31T10:00:00+05:30", date(2028, 2, 29)),
        (60, "2028-02-29T10:00:00+05:30", date(2033, 2, 28)),
        (60, "2026-12-31T23:59:00+05:30", date(2031, 12, 31)),
    ],
)
async def test_the_boundary_periods_clamp_to_the_end_of_the_month(
    db_session: AsyncSession,
    client_as: ClientAs,
    frozen_time: FreezeTime,
    months: int,
    instant: str,
    expected: date,
) -> None:
    frozen_time(instant)
    await make_settings(db_session, verification_validity_months=months)
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student.id), json={"status": "APPROVED"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["verified_until"] == expected.isoformat()
    assert resp.json()["proposed_verified_until"] == expected.isoformat()


async def test_a_period_changed_between_viewing_and_approving_uses_the_new_period(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    """The settings row is read on every request, never cached (permissions.md §4).

    The session already holds the row from the first request; the change is plain SQL the ORM
    does not see (another process), so a stale identity-map value would give 2027-06-12.
    """
    frozen_time("2026-12-12T10:00:00+05:30")
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    seen = (await client_as(admin).get(f"/api/v1/admin/users/{student.id}")).json()

    await db_session.execute(text("UPDATE system_settings SET verification_validity_months = 12"))
    resp = await client_as(admin).patch(_url(student.id), json={"status": "APPROVED"})

    assert seen["proposed_verified_until"] == "2027-06-12"
    assert resp.status_code == 200, resp.text
    assert resp.json()["verified_until"] == "2027-12-12"
