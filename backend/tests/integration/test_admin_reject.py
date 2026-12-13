"""PATCH /api/v1/admin/users/{id}/status: reject an ID against PostgreSQL (#40).

Checks the response, the stored row, `GET /me`, and the one audit row and one email row, which
are written in the same transaction as the status change.
"""

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.core.errors import ApiError
from app.core.time import today_ist
from app.models import AuditLog, EmailOutbox, User
from app.models.enums import RejectionCode, Role, VerificationStatus
from app.services import admin_users as admin_users_service
from app.services.verification import DEFAULT_REJECTION_MESSAGES
from tests import imaging
from tests.conftest import ClientAs, FreezeTime, make_test_config
from tests.factories import make_settings, make_staff, make_student

pytestmark = pytest.mark.db

S = VerificationStatus


def _url(user: User | uuid.UUID) -> str:
    user_id = user.id if isinstance(user, User) else user
    return f"/api/v1/admin/users/{user_id}/status"


def _body(**fields: Any) -> dict[str, Any]:
    return {"status": "REVOKED", "reason": "Please retake the photo.", **fields}


async def _audit_rows(db: AsyncSession, student: User) -> list[AuditLog]:
    stmt = select(AuditLog).where(AuditLog.target_id == str(student.id))
    return list((await db.scalars(stmt)).all())


async def _emails(db: AsyncSession, student: User) -> list[EmailOutbox]:
    stmt = select(EmailOutbox).where(EmailOutbox.to_email == student.email)
    return list((await db.scalars(stmt)).all())


async def _unchanged(db: AsyncSession, student: User, status: VerificationStatus) -> None:
    await db.refresh(student)
    assert student.verification_status == status
    assert student.rejection_code is None
    assert student.rejection_message is None
    assert student.rejected_at is None
    assert await _audit_rows(db, student) == []
    assert await _emails(db, student) == []


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session, verification_validity_months=6)


@pytest.fixture
def test_config(tmp_path: Path) -> AppConfig:
    """Re-uploaded photos go to this test's own directory."""
    storage = tmp_path / "id-cards"
    storage.mkdir()
    return make_test_config(ID_CARD_STORAGE_DIR=storage)


@pytest.mark.parametrize("code", list(RejectionCode))
async def test_each_reason_code_is_stored_with_the_exact_message(
    db_session: AsyncSession, client_as: ClientAs, code: RejectionCode
) -> None:
    admin = await make_staff(db_session, role=Role.RECEPTION_ADMIN, full_name="Ravi Kumar")
    student = await make_student(db_session, status=S.PENDING)
    message = f"  Custom text for {code.value}.  "

    resp = await client_as(admin).patch(
        _url(student),
        json=_body(reason_code=code.value, reason=message, expected_status="PENDING"),
    )

    assert resp.status_code == 200, resp.text
    item = resp.json()
    assert item["verification_status"] == "REVOKED"
    assert item["rejection"]["reason_code"] == code.value
    assert item["rejection"]["message"] == message.strip()
    assert item["rejection"]["rejected_by"] == {"id": str(admin.id), "full_name": "Ravi Kumar"}
    await db_session.refresh(student)
    assert student.verification_status == S.REVOKED
    assert student.rejection_code == code
    assert student.rejection_message == message.strip()
    assert student.rejected_by == admin.id
    assert student.rejected_at is not None
    assert student.id_card_front_path is not None
    assert student.id_card_back_path is not None
    audits = await _audit_rows(db_session, student)
    assert len(audits) == 1
    assert audits[0].action_type == "ID_REJECTED"
    assert audits[0].actor_id == admin.id
    assert audits[0].details["before"]["verification_status"] == "PENDING"
    assert audits[0].details["after"]["verification_status"] == "REVOKED"
    assert audits[0].details["reason_code"] == code.value
    assert audits[0].details["reason"] == message.strip()
    emails = await _emails(db_session, student)
    assert len(emails) == 1
    assert emails[0].template == "VERIFICATION_REVOKED"
    assert emails[0].payload == {
        "full_name": student.full_name,
        "reason": message.strip(),
        "reason_code": code.value,
        "reupload_path": "/onboarding/photos",
    }


@pytest.mark.parametrize("code", [c for c in RejectionCode if c != RejectionCode.OTHER])
async def test_without_a_reason_the_default_message_for_the_code_is_stored(
    db_session: AsyncSession, client_as: ClientAs, code: RejectionCode
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(
        _url(student), json={"status": "REVOKED", "reason_code": code.value}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["rejection"]["message"] == DEFAULT_REJECTION_MESSAGES[code]
    emails = await _emails(db_session, student)
    assert emails[0].payload["reason"] == DEFAULT_REJECTION_MESSAGES[code]


async def test_a_missing_reason_code_means_other(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student), json=_body())

    assert resp.status_code == 200, resp.text
    assert resp.json()["rejection"]["reason_code"] == "OTHER"


async def test_the_student_sees_the_message_on_me_without_the_staff_name(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session, full_name="Ravi Kumar")
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(
        _url(student), json=_body(reason_code="PHOTO_UNCLEAR", reason="Retake in good light.")
    )
    assert resp.status_code == 200, resp.text

    me = await client_as(student).get("/api/v1/me")
    assert me.status_code == 200
    assert me.json()["verification_status"] == "REVOKED"
    rejection = me.json()["rejection"]
    assert rejection["message"] == "Retake in good light."
    assert rejection["reason_code"] == "PHOTO_UNCLEAR"
    assert "Ravi" not in me.text


async def test_html_is_stored_as_plain_text_and_control_characters_are_removed(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    raw = "<script>alert(1)</script>\x00 <b>blurry</b>\x07"

    resp = await client_as(admin).patch(_url(student), json=_body(reason=raw))

    assert resp.status_code == 200, resp.text
    expected = "<script>alert(1)</script> <b>blurry</b>"
    assert resp.json()["rejection"]["message"] == expected
    await db_session.refresh(student)
    assert student.rejection_message == expected


@pytest.mark.parametrize(
    "body",
    [
        {"status": "REVOKED"},
        {"status": "REVOKED", "reason_code": "OTHER"},
        {"status": "REVOKED", "reason": ""},
        {"status": "REVOKED", "reason": "    "},
        {"status": "REVOKED", "reason": "abcd"},
        {"status": "REVOKED", "reason": "x" * 301},
        {"status": "REVOKED", "reason": "ok\x00\x01 "},
        {"status": "REVOKED", "reason_code": "BLURRY_PHOTO", "reason": "Not a real code."},
        {"status": "REVOKED", "reason": "Fine reason.", "extra": 1},
    ],
)
async def test_an_invalid_reason_is_a_validation_error_and_changes_nothing(
    db_session: AsyncSession, client_as: ClientAs, body: dict[str, Any]
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student), json=body)

    assert resp.status_code == 422
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    await _unchanged(db_session, student, S.PENDING)


async def test_the_longest_allowed_reason_is_accepted(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student), json=_body(reason="x" * 300))

    assert resp.status_code == 200, resp.text
    assert resp.json()["rejection"]["message"] == "x" * 300


@pytest.mark.parametrize("status", [S.APPROVED, S.EXPIRED, S.REVOKED])
async def test_only_a_waiting_student_can_be_rejected(
    db_session: AsyncSession, client_as: ClientAs, status: VerificationStatus
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=status)

    resp = await client_as(admin).patch(_url(student), json=_body())

    assert resp.status_code == 409
    assert resp.json()["error_code"] == "INVALID_STATUS_TRANSITION"
    await db_session.refresh(student)
    assert student.verification_status == status
    assert await _audit_rows(db_session, student) == []
    assert await _emails(db_session, student) == []


async def test_a_stale_expected_status_is_a_conflict(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student), json=_body(expected_status="APPROVED"))

    assert resp.status_code == 409
    assert resp.json()["error_code"] == "INVALID_STATUS_TRANSITION"
    await _unchanged(db_session, student, S.PENDING)


async def test_a_second_rejection_of_the_same_student_is_a_conflict(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    client = client_as(admin)

    first = await client.patch(_url(student), json=_body(expected_status="PENDING"))
    second = await client.patch(_url(student), json=_body(expected_status="PENDING"))

    assert first.status_code == 200
    assert second.status_code == 409
    assert len(await _audit_rows(db_session, student)) == 1
    assert len(await _emails(db_session, student)) == 1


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
    ("role", "code"), [(Role.VIEW_ONLY, "FORBIDDEN_ROLE"), (Role.STUDENT, "FORBIDDEN")]
)
async def test_view_only_and_students_are_forbidden(
    db_session: AsyncSession, client_as: ClientAs, role: Role, code: str
) -> None:
    caller = (
        await make_student(db_session)
        if role == Role.STUDENT
        else await make_staff(db_session, role=role)
    )
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(caller).patch(_url(student), json=_body())

    assert resp.status_code == 403
    assert resp.json()["error_code"] == code
    await _unchanged(db_session, student, S.PENDING)


async def test_a_rejected_student_can_be_approved_later_and_the_rejection_clears(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    client = client_as(admin)

    assert (await client.patch(_url(student), json=_body())).status_code == 200
    resp = await client.patch(
        _url(student), json={"status": "APPROVED", "expected_status": "REVOKED"}
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["rejection"] is None


@pytest.mark.parametrize("escape", ["\\ud800", "\\udfff", "\\udc00\\ud800"])
async def test_a_lone_surrogate_in_the_reason_is_a_validation_error(
    db_session: AsyncSession, client_as: ClientAs, escape: str
) -> None:
    """JSON may carry an unpaired surrogate escape; it cannot be stored as UTF-8 text."""
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    raw = '{"status": "REVOKED", "reason": "Retake ' + escape + ' the photo."}'

    resp = await client_as(admin).patch(
        _url(student), content=raw, headers={"Content-Type": "application/json"}
    )

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    await _unchanged(db_session, student, S.PENDING)


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        ("Your photo is blurry.\nPlease retake it.", "Your photo is blurry. Please retake it."),
        ("Line one.\r\nLine two.", "Line one. Line two."),
        ("Tab\tseparated words", "Tab separated words"),
        ("Front\u0085back", "Front back"),
    ],
)
async def test_line_breaks_and_tabs_keep_the_words_apart(
    db_session: AsyncSession, client_as: ClientAs, raw: str, stored: str
) -> None:
    """The preview renders a line break as a space, so the stored text must not glue words."""
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student), json=_body(reason=raw))

    assert resp.status_code == 200, resp.text
    assert resp.json()["rejection"]["message"] == stored
    await db_session.refresh(student)
    assert student.rejection_message == stored


# --- Coverage: headers, time, queue, re-upload, permissions ------------------------------------


async def test_the_response_is_not_cached_and_rejected_at_is_the_ist_time(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    frozen_time("2026-12-11T23:59:30+05:30")
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student), json=_body())

    assert resp.status_code == 200, resp.text
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.json()["rejection"]["rejected_at"] == "2026-12-11T23:59:30+05:30"


async def test_a_rejected_student_leaves_the_queue_and_is_listed_as_revoked(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    client = client_as(admin)
    before = (await client.get("/api/v1/admin/users")).json()

    assert (await client.patch(_url(student), json=_body())).status_code == 200

    pending = (await client.get("/api/v1/admin/users")).json()
    revoked = (await client.get("/api/v1/admin/users", params={"status": "REVOKED"})).json()
    assert pending["waiting_count"] == before["waiting_count"] - 1
    assert str(student.id) not in {item["id"] for item in pending["items"]}
    assert [item["id"] for item in revoked["items"]] == [str(student.id)]
    detail = (await client.get(f"/api/v1/admin/users/{student.id}")).json()
    assert detail["rejection"]["message"] == "Please retake the photo."


async def test_a_re_upload_after_the_rejection_puts_the_student_back_in_the_queue(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)
    assert (await client_as(admin).patch(_url(student), json=_body())).status_code == 200

    upload = await client_as(student).post(
        "/api/v1/me/onboarding",
        data={
            "program_id": str(student.program_id),
            "admission_year": str(student.admission_year),
            "consent": "true",
        },
        files={
            "front_image": ("front.jpg", imaging.encode((640, 480), "JPEG"), "image/jpeg"),
            "back_image": ("back.png", imaging.encode((640, 480), "PNG"), "image/png"),
        },
    )

    assert upload.status_code == 200, upload.text
    me = (await client_as(student).get("/api/v1/me")).json()
    assert (me["verification_status"], me["rejection"]) == ("PENDING", None)
    queue = (await client_as(admin).get("/api/v1/admin/users")).json()
    assert str(student.id) in {item["id"] for item in queue["items"]}


async def test_a_reception_admin_outside_id_approver_roles_cannot_reject(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_settings(db_session, id_approver_roles=["super_admin"])
    reception = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(reception).patch(_url(student), json=_body())

    assert resp.status_code == 403
    assert resp.json()["error_code"] == "FORBIDDEN_ROLE"
    await _unchanged(db_session, student, S.PENDING)


async def test_without_a_session_or_csrf_token_nothing_changes(
    db_session: AsyncSession,
    client_as: ClientAs,
    client: httpx.AsyncClient,
    test_config: AppConfig,
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    anonymous = await client.patch(
        _url(student), json=_body(), headers={"Origin": test_config.CORS_ORIGINS[0]}
    )
    signed_in = client_as(admin)
    del signed_in.headers["X-CSRF-Token"]
    no_token = await signed_in.patch(_url(student), json=_body())

    assert (anonymous.status_code, anonymous.json()["error_code"]) == (401, "UNAUTHENTICATED")
    assert (no_token.status_code, no_token.json()["error_code"]) == (403, "CSRF_FAILED")
    await _unchanged(db_session, student, S.PENDING)


async def test_an_approval_that_lapsed_counts_as_expired_and_cannot_be_rejected(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(
        db_session, status=S.APPROVED, verified_until=today_ist() - timedelta(days=1)
    )

    resp = await client_as(admin).patch(_url(student), json=_body(expected_status="APPROVED"))

    assert resp.status_code == 409
    assert resp.json()["error_code"] == "INVALID_STATUS_TRANSITION"
    await _unchanged(db_session, student, S.APPROVED)


@pytest.mark.parametrize("code", [None, RejectionCode.OTHER])
async def test_the_service_refuses_other_without_a_message(
    db_session: AsyncSession, code: RejectionCode | None
) -> None:
    """The schema already refuses this; the service checks again for other callers (#42)."""
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    with pytest.raises(ApiError) as caught:
        await admin_users_service.reject_student(
            db_session, actor=admin, user_id=student.id, reason_code=code, reason=None
        )

    assert (caught.value.status_code, caught.value.error_code) == (422, "VALIDATION_ERROR")
    await _unchanged(db_session, student, S.PENDING)


# --- Attacks -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"status": "REVOKED", "reason": 12345},
        {"status": "REVOKED", "reason": ["Retake the photo."]},
        {"status": "REVOKED", "reason": {"text": "Retake the photo."}},
        {"status": "REVOKED", "reason": True},
        {"status": "REVOKED", "reason": None, "reason_code": None},
        {"status": "REVOKED", "reason_code": "photo_unclear"},
        {"status": "REVOKED", "reason_code": 1, "reason": "Retake the photo."},
        {"status": "REVOKED", "reason_code": "", "reason": "Retake the photo."},
        {"status": "revoked", "reason": "Retake the photo."},
        {"status": "PENDING", "reason": "Retake the photo."},
        {"status": "EXPIRED", "reason": "Retake the photo."},
        {"status": None, "reason": "Retake the photo."},
        {"reason": "Retake the photo."},
        {"status": "APPROVED", "reason": "Retake the photo."},
        {"status": "REVOKED", "reason": "Retake the photo.", "verified_until": "2027-01-01"},
        {"status": "REVOKED", "reason": "Retake the photo.", "expected_status": "WAITING"},
        {"status": "REVOKED", "reason": "Retake the photo.", "rejected_by": str(uuid.uuid4())},
        {"status": "REVOKED", "reason": "x" * 100_000},
        {"status": "REVOKED", "reason": "\u00a0\u3000\u2003 \u00a0"},
        {"status": "REVOKED", "reason": "\x00" * 10},
    ],
)
async def test_malformed_bodies_are_validation_errors_and_change_nothing(
    db_session: AsyncSession, client_as: ClientAs, body: dict[str, Any]
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student), json=body)

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    assert "Retake" not in resp.text  # field errors never echo the input
    await _unchanged(db_session, student, S.PENDING)


@pytest.mark.parametrize(
    "content", [b"", b"null", b"[]", b'"REVOKED"', b"{not json", b"\xff\xfe{}"]
)
async def test_a_body_that_is_not_an_object_is_a_validation_error(
    db_session: AsyncSession, client_as: ClientAs, content: bytes
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(
        _url(student), content=content, headers={"Content-Type": "application/json"}
    )

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    await _unchanged(db_session, student, S.PENDING)


@pytest.mark.parametrize("path_id", ["not-a-uuid", "1", "../../me", "%00", "' OR 1=1 --"])
async def test_a_malformed_id_is_refused_before_any_query(
    db_session: AsyncSession, client_as: ClientAs, path_id: str
) -> None:
    admin = await make_staff(db_session)

    resp = await client_as(admin).patch(f"/api/v1/admin/users/{path_id}/status", json=_body())

    assert resp.status_code in (404, 422), resp.text
    assert resp.json()["error_code"] in ("NOT_FOUND", "VALIDATION_ERROR")


@pytest.mark.parametrize("method", ["PUT", "POST", "DELETE"])
async def test_other_methods_are_not_allowed(
    db_session: AsyncSession, client_as: ClientAs, method: str
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).request(method, _url(student), json=_body())

    assert resp.status_code == 405
    await _unchanged(db_session, student, S.PENDING)


@pytest.mark.parametrize(
    "reason",
    [
        "'; DROP TABLE users; --",
        "100% _blurry_ \\ photo",
        "{{ reupload_url }} ${jndi:ldap://x} %s %(name)s",
        "\u0915\u0943\u092a\u092f\u093e \u092b\u093f\u0930 "
        "\u0938\u0947 \u092d\u0947\u091c\u0947\u0902",
        "\U0001f4f8" * 300,
        "e\u0301" * 150,
        "\u00a0 padded with no-break spaces \u3000",
    ],
)
async def test_unusual_text_is_stored_exactly_as_plain_text(
    db_session: AsyncSession, client_as: ClientAs, reason: str
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(_url(student), json=_body(reason=reason))

    assert resp.status_code == 200, resp.text
    assert resp.json()["rejection"]["message"] == reason.strip()
    await db_session.refresh(student)
    assert student.rejection_message == reason.strip()
    (email,) = await _emails(db_session, student)
    assert email.payload["reason"] == reason.strip()


async def test_the_length_limits_count_characters_after_cleaning(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    client = client_as(admin)
    padded = await make_student(db_session, status=S.PENDING)
    too_long = await make_student(db_session, status=S.PENDING)
    five = await make_student(db_session, status=S.PENDING)

    ok = await client.patch(_url(padded), json=_body(reason="\n\t " + "y" * 300 + " \x00\r\n"))
    over = await client.patch(_url(too_long), json=_body(reason="\U0001f4f8" * 301))
    shortest = await client.patch(_url(five), json=_body(reason=" \x07abcde\x07 "))

    assert ok.status_code == 200, ok.text
    assert ok.json()["rejection"]["message"] == "y" * 300
    assert over.status_code == 422
    await _unchanged(db_session, too_long, S.PENDING)
    assert shortest.status_code == 200, shortest.text
    assert shortest.json()["rejection"]["message"] == "abcde"


async def test_a_reason_of_only_invisible_characters_is_refused(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    # Decision of 13 Dec 2026: invisible characters don't count towards the 5-character minimum.
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(
        _url(student), json=_body(reason="\u200b\u200c\u200d\u2060\u202e")
    )

    assert resp.status_code == 422
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    await _unchanged(db_session, student, S.PENDING)


async def test_direction_controls_never_reach_the_student(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).patch(
        _url(student), json=_body(reason="Please \u202eretake\u202c the photo.")
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["rejection"]["message"] == "Please retake the photo."
    [email] = await _emails(db_session, student)
    assert email.payload["reason"] == "Please retake the photo."


async def test_a_student_who_has_not_sent_photos_cannot_be_rejected(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    # Decision of 13 Dec 2026: like approve, reject needs a student who has sent everything.
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING, with_id_card=False)

    resp = await client_as(admin).patch(_url(student), json=_body())

    assert resp.status_code == 400
    assert resp.json()["error_code"] == "INVALID_ONBOARDING"
    assert resp.json()["message"] == "This student hasn't sent their details and photos yet."
    await _unchanged(db_session, student, S.PENDING)


async def test_a_student_with_photos_but_no_programme_cannot_be_rejected(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING, program=None)

    resp = await client_as(admin).patch(_url(student), json=_body(reason_code="PHOTO_UNCLEAR"))

    assert resp.status_code == 400
    assert resp.json()["error_code"] == "INVALID_ONBOARDING"
    await _unchanged(db_session, student, S.PENDING)


async def test_a_stale_click_on_an_approved_student_still_says_409_first(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    # The status check runs before the onboarding check, as on approve.
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.APPROVED, with_id_card=False)

    resp = await client_as(admin).patch(_url(student), json=_body())

    assert resp.status_code == 409
    assert resp.json()["error_code"] == "INVALID_STATUS_TRANSITION"
