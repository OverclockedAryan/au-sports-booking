"""GET /api/v1/admin/users and /admin/users/{id} against PostgreSQL (#38).

Every list call filters on a per-test ``tag`` (part of each seeded name) so rows committed by other
tests never change the expected lists; ``waiting_count`` is compared with a baseline instead.
"""

import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now_utc, today_ist
from app.models.enums import RejectionCode, Role, VerificationStatus
from app.models.user import User
from app.services.verification import add_months
from tests.conftest import ClientAs, FreezeTime
from tests.factories import make_program, make_settings, make_staff, make_student

pytestmark = pytest.mark.db

LIST_URL = "/api/v1/admin/users"
S = VerificationStatus


@pytest.fixture(autouse=True)
async def _default_settings(db_session: AsyncSession) -> None:
    """The ``system_settings`` row (``id_approver_roles`` = Super admin + Reception admin)."""
    await make_settings(db_session)


@pytest.fixture
def tag() -> str:
    return f"zq{uuid.uuid4().hex[:10]}"


async def _student(db: AsyncSession, tag: str, name: str, **fields: Any) -> User:
    return await make_student(
        db, full_name=f"{name} {tag}", email=f"{name.lower()}.{tag}@ahduni.edu.in", **fields
    )


async def _list(client_as: ClientAs, viewer: User, tag: str, **params: Any) -> dict[str, Any]:
    query: dict[str, Any] = {"q": tag, **params}
    resp = await client_as(viewer).get(LIST_URL, params=query)
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


def _names(body: dict[str, Any]) -> list[str]:
    return [item["full_name"].split()[0] for item in body["items"]]


async def test_the_queue_is_oldest_first_and_skips_incomplete_students(
    db_session: AsyncSession, client_as: ClientAs, tag: str
) -> None:
    admin = await make_staff(db_session)
    now = now_utc()
    await _student(
        db_session, tag, "Newest", status=S.PENDING, id_card_uploaded_at=now - timedelta(hours=1)
    )
    await _student(
        db_session, tag, "Oldest", status=S.PENDING, id_card_uploaded_at=now - timedelta(hours=5)
    )
    await _student(
        db_session, tag, "Middle", status=S.PENDING, id_card_uploaded_at=now - timedelta(hours=3)
    )
    await _student(db_session, tag, "Nophotos", status=S.PENDING, with_id_card=False)

    body = await _list(client_as, admin, tag)

    assert _names(body) == ["Oldest", "Middle", "Newest"]
    assert body["total"] == 3
    assert body["page"] == 1
    assert body["page_size"] == 25


async def test_waiting_count_ignores_filters_and_tracks_the_oldest(
    db_session: AsyncSession, client_as: ClientAs, tag: str
) -> None:
    admin = await make_staff(db_session)
    baseline = await _list(client_as, admin, tag)
    ancient = now_utc() - timedelta(days=3650)
    await _student(db_session, tag, "Waiting", status=S.PENDING, id_card_uploaded_at=ancient)
    await _student(db_session, tag, "Done", status=S.APPROVED)

    body = await _list(client_as, admin, tag, status="APPROVED")

    assert _names(body) == ["Done"]
    assert body["waiting_count"] == baseline["waiting_count"] + 1
    assert body["oldest_waiting_since"].endswith("+05:30")
    assert datetime.fromisoformat(body["oldest_waiting_since"]) == ancient
    other = await _list(client_as, admin, "no-such-" + tag, status="REVOKED")
    assert other["items"] == []
    assert other["waiting_count"] == body["waiting_count"]


async def test_every_status_filter_uses_the_effective_status(
    db_session: AsyncSession, client_as: ClientAs, tag: str
) -> None:
    admin = await make_staff(db_session)
    today = today_ist()
    await _student(db_session, tag, "Pending", status=S.PENDING)
    await _student(db_session, tag, "Active", status=S.APPROVED, verified_until=today)
    await _student(
        db_session, tag, "Lapsed", status=S.APPROVED, verified_until=today - timedelta(days=1)
    )
    await _student(db_session, tag, "Stored", status=S.EXPIRED)
    await _student(db_session, tag, "Revoked", status=S.REVOKED)

    approved = await _list(client_as, admin, tag, status="APPROVED")
    expired = await _list(client_as, admin, tag, status="EXPIRED")
    revoked = await _list(client_as, admin, tag, status="REVOKED")
    everyone = await _list(client_as, admin, tag, status="ALL")

    assert _names(approved) == ["Active"]
    assert sorted(_names(expired)) == ["Lapsed", "Stored"]
    assert {i["verification_status"] for i in expired["items"]} == {"EXPIRED"}
    assert _names(revoked) == ["Revoked"]
    assert _names(everyone) == ["Active", "Lapsed", "Pending", "Revoked", "Stored"]
    assert [i["full_name"] for i in everyone["items"]] == sorted(
        i["full_name"] for i in everyone["items"]
    )


async def test_approved_and_expired_are_ordered_by_verified_until(
    db_session: AsyncSession, client_as: ClientAs, tag: str
) -> None:
    admin = await make_staff(db_session)
    today = today_ist()
    await _student(db_session, tag, "Later", verified_until=today + timedelta(days=20))
    await _student(db_session, tag, "Sooner", verified_until=today + timedelta(days=2))

    body = await _list(client_as, admin, tag, status="APPROVED")

    assert _names(body) == ["Sooner", "Later"]


async def test_revoked_are_newest_rejection_first(
    db_session: AsyncSession, client_as: ClientAs, tag: str
) -> None:
    admin = await make_staff(db_session)
    now = now_utc()
    for name, hours in (("Older", 5), ("Newer", 1)):
        await _student(
            db_session,
            tag,
            name,
            status=S.REVOKED,
            rejection_code=RejectionCode.OTHER,
            rejection_message="Retake",
            rejected_at=now - timedelta(hours=hours),
            rejected_by=admin.id,
        )

    body = await _list(client_as, admin, tag, status="REVOKED")

    assert _names(body) == ["Newer", "Older"]
    rejection = body["items"][0]["rejection"]
    assert rejection["reason_code"] == "OTHER"
    assert rejection["message"] == "Retake"
    assert rejection["rejected_by"] == {"id": str(admin.id), "full_name": admin.full_name}


async def test_expiring_within_days_boundaries(
    db_session: AsyncSession, client_as: ClientAs, tag: str
) -> None:
    admin = await make_staff(db_session)
    today = today_ist()
    for name, days in (("Yesterday", -1), ("Today", 0), ("Edge", 30), ("Beyond", 31)):
        await _student(db_session, tag, name, verified_until=today + timedelta(days=days))

    body = await _list(client_as, admin, tag, status="APPROVED", expiring_within_days=30)

    assert _names(body) == ["Today", "Edge"]


@pytest.mark.parametrize("status", ["PENDING", "EXPIRED", "REVOKED", "ALL"])
async def test_expiring_within_days_needs_approved(
    db_session: AsyncSession, client_as: ClientAs, tag: str, status: str
) -> None:
    admin = await make_staff(db_session)

    resp = await client_as(admin).get(
        LIST_URL, params={"status": status, "expiring_within_days": 7}
    )

    assert resp.status_code == 422
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


async def test_search_is_case_insensitive_on_name_and_email_and_literal(
    db_session: AsyncSession, client_as: ClientAs, tag: str
) -> None:
    admin = await make_staff(db_session)
    await make_student(
        db_session, status=S.PENDING, full_name=f"Aarav {tag}", email=f"a1.{tag}@ahduni.edu.in"
    )
    await make_student(
        db_session, status=S.PENDING, full_name=f"100% Real {tag}", email=f"b2.{tag}@ahduni.edu.in"
    )
    await make_student(
        db_session, status=S.PENDING, full_name=f"100 Fake {tag}", email=f"c_3.{tag}@ahduni.edu.in"
    )

    by_name = await _list(client_as, admin, f"AARAV {tag.upper()}")
    by_email = await _list(client_as, admin, f"B2.{tag}".upper())
    percent = await _list(client_as, admin, f"100% Real {tag}")
    wildcard = await _list(client_as, admin, "100%")
    underscore = await _list(client_as, admin, f"c_3.{tag}")
    stray_underscore = await _list(client_as, admin, f"c13.{tag}")

    assert [i["full_name"] for i in by_name["items"]] == [f"Aarav {tag}"]
    assert [i["email"] for i in by_email["items"]] == [f"b2.{tag}@ahduni.edu.in"]
    assert [i["full_name"] for i in percent["items"]] == [f"100% Real {tag}"]
    assert all("100%" in i["full_name"] for i in wildcard["items"])
    assert [i["email"] for i in underscore["items"]] == [f"c_3.{tag}@ahduni.edu.in"]
    assert stray_underscore["items"] == []


async def test_a_percent_sign_alone_does_not_match_everything(
    db_session: AsyncSession, client_as: ClientAs, tag: str
) -> None:
    admin = await make_staff(db_session)
    await _student(db_session, tag, "Plain", status=S.PENDING)

    resp = await client_as(admin).get(LIST_URL, params={"q": "%%"})

    assert resp.status_code == 200
    assert all("%%" in (i["full_name"] or "") + i["email"] for i in resp.json()["items"])


@pytest.mark.parametrize("q", ["a", " a ", "x" * 101])
async def test_search_length_is_bounded(
    db_session: AsyncSession, client_as: ClientAs, q: str
) -> None:
    admin = await make_staff(db_session)

    resp = await client_as(admin).get(LIST_URL, params={"q": q})

    assert resp.status_code == 422
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


async def test_pagination_totals_and_cap(
    db_session: AsyncSession, client_as: ClientAs, tag: str
) -> None:
    admin = await make_staff(db_session)
    now = now_utc()
    for index in range(5):
        await _student(
            db_session,
            tag,
            f"Student{index}",
            status=S.PENDING,
            id_card_uploaded_at=now - timedelta(hours=10 - index),
        )

    second = await _list(client_as, admin, tag, page=2, page_size=2)
    last = await _list(client_as, admin, tag, page=3, page_size=2)
    beyond = await _list(client_as, admin, tag, page=4, page_size=2)

    assert _names(second) == ["Student2", "Student3"]
    assert second["total"] == 5
    assert second["page"] == 2
    assert second["page_size"] == 2
    assert _names(last) == ["Student4"]
    assert beyond["items"] == []
    assert beyond["total"] == 5
    for bad in ({"page_size": 101}, {"page_size": 0}, {"page": 0}):
        resp = await client_as(admin).get(LIST_URL, params=bad)
        assert resp.status_code == 422


async def test_staff_are_never_listed(
    db_session: AsyncSession, client_as: ClientAs, tag: str
) -> None:
    admin = await make_staff(db_session)
    await make_staff(db_session, role=Role.VIEW_ONLY, full_name=f"Staffer {tag}")

    for status in ("ALL", "APPROVED", "PENDING"):
        assert (await _list(client_as, admin, tag, status=status))["items"] == []


async def test_the_item_has_exactly_the_documented_fields_and_no_file_paths(
    db_session: AsyncSession, client_as: ClientAs, tag: str
) -> None:
    admin = await make_staff(db_session, full_name="Approver Ann")
    program = await make_program(db_session, name=f"B.Tech {tag}")
    student = await _student(
        db_session,
        tag,
        "Aarav",
        status=S.APPROVED,
        program=program,
        admission_year=2024,
        approved_by=admin.id,
        approved_at=now_utc(),
    )

    body = await _list(client_as, admin, tag, status="APPROVED")
    item = body["items"][0]

    assert set(body) == {
        "items",
        "total",
        "page",
        "page_size",
        "waiting_count",
        "oldest_waiting_since",
    }
    assert set(item) == {
        "id",
        "email",
        "full_name",
        "program",
        "admission_year",
        "verification_status",
        "verified_until",
        "id_card_uploaded_at",
        "has_front_photo",
        "has_back_photo",
        "front_photo_url",
        "back_photo_url",
        "approved_at",
        "approved_by",
        "rejection",
        "proposed_verified_until",
        "proposed_verified_until_source",
    }
    assert item["program"] == {"id": program.id, "name": program.name}
    assert item["admission_year"] == 2024
    assert item["has_front_photo"] is True
    assert item["has_back_photo"] is True
    assert item["front_photo_url"] == f"/api/v1/admin/users/{student.id}/id-card/front"
    assert item["back_photo_url"] == f"/api/v1/admin/users/{student.id}/id-card/back"
    assert item["approved_by"] == {"id": str(admin.id), "full_name": "Approver Ann"}
    assert item["id_card_uploaded_at"].endswith("+05:30")
    assert item["rejection"] is None
    # Always filled in (ADR-012 / #148): today + verification_validity_months (6 by default).
    assert item["proposed_verified_until"] == add_months(today_ist(), 6).isoformat()
    assert item["proposed_verified_until_source"] == "validity_months"
    assert student.id_card_front_path is not None
    assert student.id_card_front_path not in str(body)
    assert "id_card_front_path" not in str(body)


async def test_a_lapsed_approval_reads_expired_in_the_item(
    db_session: AsyncSession, client_as: ClientAs, tag: str
) -> None:
    admin = await make_staff(db_session)
    await _student(
        db_session,
        tag,
        "Lapsed",
        status=S.APPROVED,
        verified_until=today_ist() - timedelta(days=3),
    )

    body = await _list(client_as, admin, tag, status="EXPIRED")

    assert body["items"][0]["verification_status"] == "EXPIRED"


async def test_detail_returns_the_student_and_404s_for_staff_and_unknown_ids(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    other_staff = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    student = await make_student(db_session, status=S.PENDING)
    client = client_as(admin)

    ok = await client.get(f"{LIST_URL}/{student.id}")
    staff = await client.get(f"{LIST_URL}/{other_staff.id}")
    unknown = await client.get(f"{LIST_URL}/{uuid.uuid4()}")
    malformed = await client.get(f"{LIST_URL}/not-a-uuid")

    assert ok.status_code == 200
    assert ok.json()["id"] == str(student.id)
    assert ok.json()["email"] == student.email
    assert ok.json()["verification_status"] == "PENDING"
    assert "waiting_count" not in ok.json()
    assert staff.status_code == 404
    assert staff.json()["error_code"] == "NOT_FOUND"
    assert unknown.status_code == 404
    assert malformed.status_code == 422


async def test_detail_shows_an_incomplete_student_without_photo_links(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    student = await make_student(db_session, status=S.PENDING, with_id_card=False)

    item = (await client_as(admin).get(f"{LIST_URL}/{student.id}")).json()

    assert item["has_front_photo"] is False
    assert item["front_photo_url"] is None
    assert item["back_photo_url"] is None
    assert item["id_card_uploaded_at"] is None
    assert item["program"] is None


@pytest.mark.parametrize("path", ["", f"/{uuid.uuid4()}"])
async def test_the_role_matrix(db_session: AsyncSession, client_as: ClientAs, path: str) -> None:
    student = await make_student(db_session)
    allowed = {
        Role.SUPER_ADMIN: await make_staff(db_session, role=Role.SUPER_ADMIN),
        Role.RECEPTION_ADMIN: await make_staff(db_session, role=Role.RECEPTION_ADMIN),
    }
    view_only = await make_staff(db_session, role=Role.VIEW_ONLY)
    url = LIST_URL + path
    expected_ok = 200 if path == "" else 404

    for user in allowed.values():
        assert (await client_as(user).get(url)).status_code == expected_ok

    denied = await client_as(view_only).get(url)
    assert denied.status_code == 403
    assert denied.json()["error_code"] == "FORBIDDEN_ROLE"
    refused = await client_as(student).get(url)
    assert refused.status_code == 403
    assert refused.json()["error_code"] == "FORBIDDEN"


@pytest.mark.parametrize("path", ["", f"/{uuid.uuid4()}"])
async def test_a_reception_admin_removed_from_id_approver_roles_is_refused(
    db_session: AsyncSession, client_as: ClientAs, path: str
) -> None:
    reception = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    superadmin = await make_staff(db_session, role=Role.SUPER_ADMIN)
    await db_session.execute(text("UPDATE system_settings SET id_approver_roles = '{super_admin}'"))

    resp = await client_as(reception).get(LIST_URL + path)

    assert resp.status_code == 403
    assert resp.json()["error_code"] == "FORBIDDEN_ROLE"
    assert (await client_as(superadmin).get(LIST_URL + path)).status_code in (200, 404)


async def test_the_list_is_not_cacheable(db_session: AsyncSession, client_as: ClientAs) -> None:
    admin = await make_staff(db_session)

    resp = await client_as(admin).get(LIST_URL)

    assert resp.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("instant", "months", "expected"),
    [
        # 31 Aug + 6 months is clamped to the end of February (#148 acceptance).
        ("2026-08-31T12:00:00+05:30", 6, "2027-02-28"),
        ("2027-08-31T12:00:00+05:30", 6, "2028-02-29"),
        # 00:10 IST on 1 Dec is still 30 Nov in UTC: the IST date counts.
        ("2026-12-01T00:10:00+05:30", 6, "2027-06-01"),
        ("2026-12-12T12:00:00+05:30", 1, "2027-01-12"),
        ("2026-12-12T12:00:00+05:30", 60, "2031-12-12"),
    ],
)
async def test_every_item_proposes_today_plus_the_configured_period(
    db_session: AsyncSession,
    client_as: ClientAs,
    frozen_time: FreezeTime,
    tag: str,
    instant: str,
    months: int,
    expected: str,
) -> None:
    frozen_time(instant)
    await make_settings(db_session, verification_validity_months=months)
    admin = await make_staff(db_session)
    students = [
        await _student(db_session, tag, name, status=status)
        for name, status in (
            ("Pending", S.PENDING),
            ("Approved", S.APPROVED),
            ("Revoked", S.REVOKED),
            ("Expired", S.EXPIRED),
        )
    ]

    body = await _list(client_as, admin, tag, status="ALL")
    details = [
        (await client_as(admin).get(f"{LIST_URL}/{student.id}")).json() for student in students
    ]

    assert len(body["items"]) == 4
    for item in [*body["items"], *details]:
        assert item["proposed_verified_until"] == expected
        assert item["proposed_verified_until_source"] == "validity_months"
