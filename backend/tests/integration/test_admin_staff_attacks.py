"""``/api/v1/admin/staff`` under attack (#68): refused roles, bad input, replays and references.

Every refusal must leave the ``users`` rows and ``audit_logs`` exactly as they were.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.models import AuditLog, User
from app.models.enums import AuditAction, BookingStatus, Role, VerificationStatus
from tests.conftest import ClientAs, FreezeTime
from tests.factories import (
    make_block,
    make_booking,
    make_settings,
    make_staff,
    make_student,
    make_venue,
)

pytestmark = pytest.mark.db

STAFF_PATH = "/api/v1/admin/staff"
S = VerificationStatus


def _url(user: User | uuid.UUID | str) -> str:
    return f"{STAFF_PATH}/{user.id if isinstance(user, User) else user}"


async def _audit_count(db: AsyncSession) -> int:
    return (await db.scalar(select(func.count()).select_from(AuditLog))) or 0


async def _role(db: AsyncSession, user: User) -> tuple[Role, VerificationStatus] | None:
    """The row as stored now (a column query, so no stale ORM state is read)."""
    stmt = select(User.role, User.verification_status).where(User.id == user.id)
    row = (await db.execute(stmt)).one_or_none()
    return None if row is None else (row.role, row.verification_status)


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


# --- Refused callers ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "code"),
    [
        (Role.RECEPTION_ADMIN, "FORBIDDEN_ROLE"),
        (Role.VIEW_ONLY, "FORBIDDEN_ROLE"),
        (Role.STUDENT, "FORBIDDEN"),
    ],
)
async def test_only_super_admins_can_list_add_change_or_remove_staff(
    db_session: AsyncSession, client_as: ClientAs, role: Role, code: str
) -> None:
    await make_staff(db_session)  # a Super admin exists, so nothing is decided by "last"
    caller = (
        await make_student(db_session)
        if role == Role.STUDENT
        else await make_staff(db_session, role=role)
    )
    victim = await make_staff(db_session, role=Role.SUPER_ADMIN)
    student = await make_student(db_session)
    caller_was = (caller.role, caller.verification_status)
    client = client_as(caller)

    attempts = [
        await client.get(STAFF_PATH),
        await client.post(STAFF_PATH, json={"email": "new.person@ahduni.edu.in"}),
        await client.post(STAFF_PATH, json={"email": student.email, "role": "super_admin"}),
        await client.post(STAFF_PATH, json={"email": caller.email, "role": "super_admin"}),
        await client.patch(_url(caller), json={"role": "super_admin"}),
        await client.patch(_url(victim), json={"role": "view_only"}),
        await client.delete(_url(victim)),
        await client.delete(_url(caller)),
    ]

    for resp in attempts:
        assert (resp.status_code, resp.json()["error_code"]) == (403, code), resp.text
    assert await _role(db_session, caller) == caller_was
    assert await _role(db_session, victim) == (Role.SUPER_ADMIN, S.APPROVED)
    assert await _role(db_session, student) == (Role.STUDENT, S.APPROVED)
    assert (
        await db_session.scalar(
            select(func.count()).select_from(User).where(User.email == "new.person@ahduni.edu.in")
        )
        == 0
    )
    assert await _audit_count(db_session) == 0


async def test_without_a_session_every_route_is_401(
    db_session: AsyncSession, client: httpx.AsyncClient, test_config: AppConfig
) -> None:
    target = await make_staff(db_session, role=Role.VIEW_ONLY)
    origin = {"Origin": test_config.CORS_ORIGINS[0]}

    attempts = [
        await client.get(STAFF_PATH),
        await client.post(STAFF_PATH, json={"email": "x.y@ahduni.edu.in"}, headers=origin),
        await client.patch(_url(target), json={"role": "super_admin"}, headers=origin),
        await client.delete(_url(target), headers=origin),
    ]

    for resp in attempts:
        assert (resp.status_code, resp.json()["error_code"]) == (401, "UNAUTHENTICATED")
    assert await _role(db_session, target) == (Role.VIEW_ONLY, S.APPROVED)


# --- Malformed input ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"email": None},
        {"email": 123},
        {"email": ["ravi@ahduni.edu.in"]},
        {"email": {"address": "ravi@ahduni.edu.in"}},
        {"email": True},
        {"email": "ravi@ahduni.edu.in", "role": None},
        {"email": "ravi@ahduni.edu.in", "role": "SUPER_ADMIN"},
        {"email": "ravi@ahduni.edu.in", "role": "admin"},
        {"email": "ravi@ahduni.edu.in", "role": "student"},
        {"email": "ravi@ahduni.edu.in", "role": ""},
        {"email": "ravi@ahduni.edu.in", "role": 1},
        {"email": "ravi@ahduni.edu.in", "role": ["super_admin"]},
        {"email": "ravi@ahduni.edu.in", "verification_status": "APPROVED"},
        {"email": "ravi@ahduni.edu.in", "id": str(uuid.uuid4())},
        {"email": "ravi@ahduni.edu.in", "full_name": "Ravi"},
        {"email": "r" * 100_000 + "@ahduni.edu.in"},
        {"email": "ravi\x00@ahduni.edu.in"},
        {"email": "ravi@ahduni.edu.in\x00"},
        {"email": "ravi@ahduni.edu.in."},
        {"email": "r\u0430vi@ahduni.edu.in"},  # Cyrillic "a"
        {"email": "ravi@\u0430hduni.edu.in"},
        {"email": "\uff52avi@ahduni.edu.in"},  # full-width "r"
        {"email": "'; DROP TABLE users; --@ahduni.edu.in"},
        {"email": "ravi@ahduni.edu.in\nBcc: x@evil.com"},
        {"email": "ravi@ahduni.edu.in, other@ahduni.edu.in"},
        {"email": "<ravi@ahduni.edu.in>"},
        {"email": '"ravi"@ahduni.edu.in'},
    ],
)
async def test_a_malformed_add_is_a_validation_error_and_writes_nothing(
    db_session: AsyncSession, client_as: ClientAs, body: dict[str, Any]
) -> None:
    actor = await make_staff(db_session)
    users_before = await db_session.scalar(select(func.count()).select_from(User))

    resp = await client_as(actor).post(STAFF_PATH, json=body)

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    assert "ravi" not in resp.text.lower()  # field errors never echo the input
    assert await db_session.scalar(select(func.count()).select_from(User)) == users_before
    assert await _audit_count(db_session) == 0


@pytest.mark.parametrize(
    "content", [b"", b"null", b"[]", b'"ravi@ahduni.edu.in"', b"{bad json", b"\xff\xfe{}"]
)
async def test_a_body_that_is_not_an_object_is_a_validation_error(
    db_session: AsyncSession, client_as: ClientAs, content: bytes
) -> None:
    actor = await make_staff(db_session)
    target = await make_staff(db_session, role=Role.VIEW_ONLY)
    client = client_as(actor)
    headers = {"Content-Type": "application/json"}

    add = await client.post(STAFF_PATH, content=content, headers=headers)
    change = await client.patch(_url(target), content=content, headers=headers)

    for resp in (add, change):
        assert (resp.status_code, resp.json()["error_code"]) == (422, "VALIDATION_ERROR")
    assert await _role(db_session, target) == (Role.VIEW_ONLY, S.APPROVED)
    assert await _audit_count(db_session) == 0


async def test_a_lone_surrogate_in_the_email_is_a_validation_error(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session)

    resp = await client_as(actor).post(
        STAFF_PATH,
        content=b'{"email": "ra\\ud800vi@ahduni.edu.in"}',
        headers={"Content-Type": "application/json"},
    )

    assert (resp.status_code, resp.json()["error_code"]) == (422, "VALIDATION_ERROR")


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"role": None},
        {"role": "SUPER_ADMIN"},
        {"role": "student"},
        {"role": "admin"},
        {"role": ""},
        {"role": 0},
        {"role": "view_only", "email": "other@ahduni.edu.in"},
        {"role": "view_only", "verification_status": "PENDING"},
        {"role": "view_only", "last_sign_in_at": None},
    ],
)
async def test_a_malformed_role_change_is_a_validation_error_and_writes_nothing(
    db_session: AsyncSession, client_as: ClientAs, body: dict[str, Any]
) -> None:
    actor = await make_staff(db_session)
    target = await make_staff(db_session, role=Role.RECEPTION_ADMIN)

    resp = await client_as(actor).patch(_url(target), json=body)

    assert (resp.status_code, resp.json()["error_code"]) == (422, "VALIDATION_ERROR")
    assert await _role(db_session, target) == (Role.RECEPTION_ADMIN, S.APPROVED)
    assert await _audit_count(db_session) == 0


@pytest.mark.parametrize("path_id", ["not-a-uuid", "1", "' OR 1=1 --", "%00", "..%2F..%2Fme"])
async def test_a_malformed_id_is_refused_before_any_query(
    db_session: AsyncSession, client_as: ClientAs, path_id: str
) -> None:
    actor = await make_staff(db_session)
    client = client_as(actor)

    for resp in (
        await client.patch(f"{STAFF_PATH}/{path_id}", json={"role": "view_only"}),
        await client.delete(f"{STAFF_PATH}/{path_id}"),
    ):
        assert resp.status_code in (404, 422), resp.text
        assert resp.json()["error_code"] in ("NOT_FOUND", "VALIDATION_ERROR")
    assert await _audit_count(db_session) == 0


@pytest.mark.parametrize(
    ("method", "path"),
    [("PUT", "{id}"), ("POST", "{id}"), ("GET", "{id}"), ("DELETE", ""), ("PATCH", "")],
)
async def test_other_methods_are_not_allowed(
    db_session: AsyncSession, client_as: ClientAs, method: str, path: str
) -> None:
    actor = await make_staff(db_session)
    target = await make_staff(db_session, role=Role.VIEW_ONLY)
    url = _url(target) if path else STAFF_PATH

    resp = await client_as(actor).request(method, url, json={"role": "super_admin"})

    assert resp.status_code == 405
    assert await _role(db_session, target) == (Role.VIEW_ONLY, S.APPROVED)


# --- Plain-text emails: no wildcards, no injection ----------------------------------------------


@pytest.mark.parametrize(
    "email", ["o'brien@ahduni.edu.in", "%@ahduni.edu.in", "r_v_@ahduni.edu.in"]
)
async def test_emails_are_matched_exactly_never_as_patterns(
    db_session: AsyncSession, client_as: ClientAs, email: str
) -> None:
    actor = await make_staff(db_session)
    await make_staff(db_session, role=Role.VIEW_ONLY, email="ravi@ahduni.edu.in")
    await make_student(db_session, email="obrien@ahduni.edu.in")

    resp = await client_as(actor).post(STAFF_PATH, json={"email": email})

    assert resp.status_code == 201, resp.text
    assert resp.json()["email"] == email
    created = await db_session.get(User, uuid.UUID(resp.json()["id"]))
    assert created is not None and created.email == email
    assert await _role(db_session, created) == (Role.VIEW_ONLY, S.APPROVED)


async def test_no_staff_email_reaches_the_logs(
    db_session: AsyncSession, client_as: ClientAs, caplog: pytest.LogCaptureFixture
) -> None:
    actor = await make_staff(db_session)
    existing = await make_staff(db_session, role=Role.VIEW_ONLY, email="kept.staff@ahduni.edu.in")
    student = await make_student(db_session, email="promoted.student@ahduni.edu.in")
    client = client_as(actor)

    with caplog.at_level(logging.DEBUG):
        statuses = [
            (await client.post(STAFF_PATH, json={"email": "secret.name@gmail.com"})).status_code,
            (
                await client.post(STAFF_PATH, json={"email": "secret name@ahduni.edu.in"})
            ).status_code,
            (await client.post(STAFF_PATH, json={"email": existing.email})).status_code,
            (await client.post(STAFF_PATH, json={"email": student.email})).status_code,
            (await client.get(STAFF_PATH)).status_code,
            (await client.delete(_url(existing))).status_code,
        ]

    assert statuses == [403, 422, 409, 201, 200, 204]
    logged = caplog.text.lower()
    for fragment in ("secret.name", "secret name", "kept.staff", "promoted.student"):
        assert fragment not in logged


# --- Replays, double submits and self-service --------------------------------------------------


async def test_replayed_changes_are_idempotent_or_refused(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session)
    invite = await make_staff(db_session, role=Role.VIEW_ONLY, signed_in=False)
    used = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    client = client_as(actor)

    first_add = await client.post(STAFF_PATH, json={"email": "twice@ahduni.edu.in"})
    second_add = await client.post(STAFF_PATH, json={"email": "TWICE@ahduni.edu.in"})
    first_patch = await client.patch(_url(used), json={"role": "view_only"})
    second_patch = await client.patch(_url(used), json={"role": "view_only"})
    first_delete = [await client.delete(_url(invite)), await client.delete(_url(used))]
    second_delete = [await client.delete(_url(invite)), await client.delete(_url(used))]
    patch_after_delete = await client.patch(_url(used), json={"role": "super_admin"})

    assert (first_add.status_code, second_add.status_code) == (201, 409)
    assert second_add.json()["error_code"] == "ALREADY_STAFF"
    assert (first_patch.status_code, second_patch.status_code) == (200, 200)
    for resp in (first_add, first_patch, *first_delete):
        assert resp.headers["Cache-Control"] == "no-store"
    assert [r.status_code for r in first_delete] == [204, 204]
    assert [(r.status_code, r.json()["error_code"]) for r in second_delete] == [
        (404, "NOT_FOUND"),
        (404, "NOT_FOUND"),
    ]
    assert (patch_after_delete.status_code, patch_after_delete.json()["error_code"]) == (
        404,
        "NOT_FOUND",
    )
    assert await _role(db_session, used) == (Role.STUDENT, S.PENDING)
    actions = sorted((await db_session.scalars(select(AuditLog.action_type))).all())
    assert actions == ["STAFF_ADDED", "STAFF_REMOVED", "STAFF_REMOVED", "STAFF_ROLE_CHANGED"]


async def test_a_super_admin_can_step_down_while_another_signed_in_one_remains(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session)
    other = await make_staff(db_session)
    client = client_as(actor)

    demoted = await client.patch(_url(actor), json={"role": "reception_admin"})
    after_demotion = await client.get(STAFF_PATH)
    restored = await client_as(other).patch(_url(actor), json={"role": "super_admin"})
    removed = await client.delete(_url(actor))
    after_removal = await client.get(STAFF_PATH)

    assert (demoted.status_code, demoted.json()["is_self"]) == (200, True)
    assert (after_demotion.status_code, after_demotion.json()["error_code"]) == (
        403,
        "FORBIDDEN_ROLE",
    )
    assert restored.status_code == 200
    assert removed.status_code == 204
    assert (after_removal.status_code, after_removal.json()["error_code"]) == (403, "FORBIDDEN")
    # A signed-in account is never deleted, only turned back into a pending student.
    assert await _role(db_session, actor) == (Role.STUDENT, S.PENDING)
    listing = (await client_as(other).get(STAFF_PATH)).json()["items"]
    assert [(item["id"], item["is_last_super_admin"]) for item in listing] == [
        (str(other.id), True)
    ]
    removal = (
        await db_session.scalars(
            select(AuditLog).where(AuditLog.action_type == AuditAction.STAFF_REMOVED)
        )
    ).one()
    assert removal.actor_id == actor.id
    assert removal.details["before"] == {"role": "super_admin"}


async def test_the_last_super_admin_cannot_be_demoted_to_any_role_or_removed(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    actor = await make_staff(db_session)
    await make_staff(db_session, signed_in=False)  # a pre-created Super admin does not count
    client = client_as(actor)

    refusals = [
        await client.patch(_url(actor), json={"role": "reception_admin"}),
        await client.patch(_url(actor), json={"role": "view_only"}),
        await client.delete(_url(actor)),
    ]
    same_role = await client.patch(_url(actor), json={"role": "super_admin"})

    for resp in refusals:
        assert (resp.status_code, resp.json()["error_code"]) == (409, "LAST_SUPER_ADMIN")
        assert resp.json()["message"] == (
            "You can't remove the last Super admin. Make someone else a Super admin first."
        )
    assert same_role.status_code == 200
    assert same_role.json()["is_last_super_admin"] is True
    assert await _role(db_session, actor) == (Role.SUPER_ADMIN, S.APPROVED)
    assert await _audit_count(db_session) == 0


# --- What a student promotion and a removal leave behind ----------------------------------------


@pytest.mark.parametrize("status", [S.PENDING, S.APPROVED, S.REVOKED, S.EXPIRED])
async def test_a_student_in_any_state_can_be_promoted_and_removed_again(
    db_session: AsyncSession, client_as: ClientAs, status: VerificationStatus
) -> None:
    actor = await make_staff(db_session)
    student = await make_student(db_session, status=status)
    client = client_as(actor)

    added = await client.post(STAFF_PATH, json={"email": student.email, "role": "view_only"})
    assert added.status_code == 201, added.text
    await db_session.refresh(student)
    assert (student.role, student.verification_status) == (Role.VIEW_ONLY, S.APPROVED)
    assert (student.verified_until, student.expiry_reminder_sent_at) == (None, None)

    removed = await client.delete(_url(student))

    assert removed.status_code == 204
    assert await _role(db_session, student) == (Role.STUDENT, S.PENDING)


async def test_list_items_carry_only_the_documented_fields_and_ist_times(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    frozen_time("2026-12-11T23:59:30+05:30")
    actor = await make_staff(db_session)
    await make_student(db_session)

    resp = await client_as(actor).get(STAFF_PATH)

    assert resp.status_code == 200
    assert resp.headers["Cache-Control"] == "no-store"
    (item,) = resp.json()["items"]
    assert set(resp.json()) == {"items"}
    assert set(item) == {
        "id",
        "email",
        "full_name",
        "role",
        "last_sign_in_at",
        "created_at",
        "pending_first_sign_in",
        "is_self",
        "is_last_super_admin",
    }
    assert item["created_at"] == "2026-12-11T23:59:30+05:30"
    assert item["last_sign_in_at"] == "2026-12-11T23:59:30+05:30"


# --- An unused invite is deleted only when nothing points at it ---------------------------------

Reference = Callable[[AsyncSession, User], Awaitable[None]]


async def _audit_actor(db: AsyncSession, invite: User) -> None:
    db.add(
        AuditLog(actor_id=invite.id, action_type="ID_APPROVED", target_type="user", target_id="x")
    )
    await db.flush()


async def _block_creator(db: AsyncSession, invite: User) -> None:
    start = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    await make_block(db, await make_venue(db), start, start.replace(hour=11), created_by=invite)


async def _own_booking(db: AsyncSession, invite: User) -> None:
    await make_booking(db, invite, await make_venue(db), datetime(2026, 12, 20, 10, tzinfo=UTC))


async def _no_show_marker(db: AsyncSession, invite: User) -> None:
    student = await make_student(db)
    await make_booking(
        db,
        student,
        await make_venue(db),
        datetime(2026, 12, 20, 10, tzinfo=UTC),
        status=BookingStatus.NO_SHOW,
        no_show_by=invite.id,
    )


async def _approver(db: AsyncSession, invite: User) -> None:
    await make_student(db, approved_by=invite.id)


async def _rejecter(db: AsyncSession, invite: User) -> None:
    await make_student(db, status=S.REVOKED, rejected_by=invite.id)


async def _settings_editor(db: AsyncSession, invite: User) -> None:
    await make_settings(db, updated_by=invite.id)


REFERENCES: dict[str, Reference] = {
    "audit_logs.actor_id": _audit_actor,
    "admin_blocks.created_by": _block_creator,
    "bookings.user_id": _own_booking,
    "bookings.no_show_by": _no_show_marker,
    "users.approved_by": _approver,
    "users.rejected_by": _rejecter,
    "system_settings.updated_by": _settings_editor,
}


async def test_every_foreign_key_to_users_is_checked_before_deleting_an_invite(
    db_session: AsyncSession,
) -> None:
    """A new FK to ``users`` must be added to ``has_user_references`` and to REFERENCES."""
    rows = await db_session.execute(
        text(
            "SELECT c.conrelid::regclass::text, a.attname FROM pg_constraint c "
            "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey) "
            "WHERE c.contype = 'f' AND c.confrelid = 'users'::regclass"
        )
    )
    assert {f"{table}.{column}" for table, column in rows} == set(REFERENCES)


@pytest.mark.parametrize("reference", list(REFERENCES))
async def test_a_referenced_invite_is_turned_back_not_deleted(
    db_session: AsyncSession, client_as: ClientAs, reference: str
) -> None:
    actor = await make_staff(db_session)
    invite = await make_staff(db_session, role=Role.RECEPTION_ADMIN, signed_in=False)
    await REFERENCES[reference](db_session, invite)
    audits_before = await _audit_count(db_session)

    resp = await client_as(actor).delete(_url(invite))

    assert resp.status_code == 204, resp.text
    assert await _role(db_session, invite) == (Role.STUDENT, S.PENDING)
    assert await _audit_count(db_session) == audits_before + 1


@pytest.mark.xfail(
    strict=True,
    reason="Product question: a staff member promoted from a student keeps their bookings "
    "(api-design.md); when they are removed and become PENDING, should their future CONFIRMED "
    "bookings be cancelled like any loss of verification? Today they are kept.",
)
async def test_removing_staff_cancels_bookings_they_kept_from_their_student_days(
    db_session: AsyncSession, client_as: ClientAs, frozen_time: FreezeTime
) -> None:
    frozen_time("2026-12-11T09:00:00+05:30")
    actor = await make_staff(db_session)
    student = await make_student(db_session)
    booking = await make_booking(
        db_session, student, await make_venue(db_session), datetime(2026, 12, 11, 12, tzinfo=UTC)
    )
    client = client_as(actor)
    assert (await client.post(STAFF_PATH, json={"email": student.email})).status_code == 201

    assert (await client.delete(_url(student))).status_code == 204

    await db_session.refresh(booking)
    assert booking.status == BookingStatus.CANCELLED_BY_ADMIN
