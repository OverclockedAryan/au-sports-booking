"""EmailOutbox / AuditLog models and their repositories, without a database (#18)."""

import re
import uuid
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any, cast

import pytest
from sqlalchemy import CheckConstraint, Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.schema import CreateIndex

from app.models import AuditLog, EmailOutbox
from app.models.enums import (
    AuditAction,
    AuditTarget,
    EmailStatus,
    EmailTemplate,
    Role,
    VerificationStatus,
)
from app.repositories.audit_logs import add_audit_log, build_audit_details
from app.repositories.email_outbox import enqueue_email

_PG = postgresql.dialect()  # type: ignore[no-untyped-call]
ACTOR_ID = uuid.UUID("0b6f4c1e-2d3a-4b5c-9d8e-7f6a5b4c3d2e")
STUDENT_ID = uuid.UUID("1c7a5d2f-3e4b-4c6d-8e9f-a0b1c2d3e4f5")


class _StubSession:
    """Records ``add``/``flush`` calls; repositories must never commit."""

    def __init__(self) -> None:
        self.added: list[object] = []
        self.flushes = 0

    def add(self, instance: object) -> None:
        self.added.append(instance)

    async def flush(self) -> None:
        self.flushes += 1

    async def commit(self) -> None:
        raise AssertionError("repositories flush only; the service commits")


def _table(model: type[object]) -> Table:
    return cast(Table, model.__table__)  # type: ignore[attr-defined]


def _checks(model: type[object]) -> dict[str, str]:
    return {
        str(constraint.name): str(constraint.sqltext)
        for constraint in _table(model).constraints
        if isinstance(constraint, CheckConstraint)
    }


def _index_ddl(model: type[object], name: str) -> str:
    index = next(index for index in _table(model).indexes if index.name == name)
    return str(CreateIndex(index).compile(dialect=_PG))


# --- Models -------------------------------------------------------------------------------


def test_email_outbox_checks() -> None:
    assert set(_checks(EmailOutbox)) == {
        "ck_email_outbox_template",
        "ck_email_outbox_status",
        "ck_email_outbox_attempts_non_negative",
        "ck_email_outbox_to_email_lowercase",
    }


@pytest.mark.parametrize(
    ("constraint", "enum_cls"),
    [("ck_email_outbox_template", EmailTemplate), ("ck_email_outbox_status", EmailStatus)],
)
def test_email_outbox_check_values_match_the_enum(constraint: str, enum_cls: type[StrEnum]) -> None:
    listed = set(re.findall(r"'([^']*)'", _checks(EmailOutbox)[constraint]))
    assert listed == {member.value for member in enum_cls}


def test_audit_logs_has_no_checks() -> None:
    """New actions and targets must not need a migration."""
    assert _checks(AuditLog) == {}


def test_index_definitions() -> None:
    assert _index_ddl(EmailOutbox, "idx_email_outbox_pending") == (
        "CREATE INDEX idx_email_outbox_pending ON email_outbox (next_attempt_at) "
        "WHERE status = 'PENDING'"
    )
    assert _index_ddl(EmailOutbox, "idx_email_outbox_sent_at") == (
        "CREATE INDEX idx_email_outbox_sent_at ON email_outbox (sent_at) WHERE status = 'SENT'"
    )
    assert _index_ddl(AuditLog, "idx_audit_logs_created") == (
        "CREATE INDEX idx_audit_logs_created ON audit_logs (created_at DESC)"
    )
    assert _index_ddl(AuditLog, "idx_audit_logs_actor_action") == (
        "CREATE INDEX idx_audit_logs_actor_action ON audit_logs (actor_id, action_type)"
    )


def test_audit_actor_foreign_key_restricts_deletes() -> None:
    (foreign_key,) = _table(AuditLog).c.actor_id.foreign_keys
    assert foreign_key.name == "fk_audit_logs_actor_id_users"
    assert foreign_key.target_fullname == "users.id"
    assert foreign_key.ondelete == "RESTRICT"


def test_email_outbox_stores_the_address_stripped_and_lowercase() -> None:
    email = EmailOutbox(to_email="  Aarav.P1@AhdUni.edu.in ")
    assert email.to_email == "aarav.p1@ahduni.edu.in"


# --- build_audit_details / add_audit_log ---------------------------------------------------


def test_details_hold_before_after_and_extra_context() -> None:
    effective_at = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)

    details = build_audit_details(
        before={"opening_time": "08:00", "verified_until": None},
        after={"opening_time": "08:10", "verified_until": date(2027, 6, 30)},
        reason="Exam week",
        effective_at=effective_at,
    )

    assert details == {
        "before": {"opening_time": "08:00", "verified_until": None},
        "after": {"opening_time": "08:10", "verified_until": "2027-06-30"},
        "reason": "Exam week",
        "effective_at": "2026-12-12T08:30:00+05:30",
    }


def test_details_leave_out_a_missing_before_or_after() -> None:
    assert build_audit_details() == {}
    assert build_audit_details(after={"name": "Court 5"}) == {"after": {"name": "Court 5"}}
    assert build_audit_details(before={"name": "Court 5"}) == {"before": {"name": "Court 5"}}


SENSITIVE_VALUE = "s3cr3t-value-that-must-not-leak"


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "smtp_password",
        "client_secret",
        "id_token",
        "refresh_token",
        "session_cookie",
        "csrf_token",
        "X-CSRF-Header",
        "jwt",
        "Authorization",
        "id_card_front_path",
        "ID_CARD_BACK_PATH",
    ],
)
@pytest.mark.parametrize("where", ["before", "after", "extra", "nested", "in_list"])
def test_details_refuse_secret_and_id_photo_keys(key: str, where: str) -> None:
    secret: dict[str, Any] = {key: SENSITIVE_VALUE}
    with pytest.raises(ValueError, match="must not include") as excinfo:
        if where == "before":
            build_audit_details(before=secret)
        elif where == "after":
            build_audit_details(after={"verification_status": "PENDING", **secret})
        elif where == "extra":
            build_audit_details(after={"name": "Court 5"}, **secret)
        elif where == "nested":
            build_audit_details(after={"student": {"profile": secret}})
        else:
            build_audit_details(after={"cancelled": [{"booking_id": 1}, secret]})
    assert SENSITIVE_VALUE not in str(excinfo.value)
    assert repr(key) in str(excinfo.value)


@pytest.mark.parametrize(
    "key",
    ["id_card_uploaded_at", "id_card_consent_at", "verified_until", "reason", "booking_id"],
)
def test_details_allow_ordinary_keys(key: str) -> None:
    assert build_audit_details(after={key: "x"}) == {"after": {key: "x"}}


async def test_add_audit_log_refuses_secret_keys_before_adding_anything() -> None:
    stub = _StubSession()
    with pytest.raises(ValueError, match="must not include"):
        await add_audit_log(
            cast(AsyncSession, stub),
            actor_id=ACTOR_ID,
            action=AuditAction.ID_PHOTOS_DELETED,
            target_type=AuditTarget.USER,
            target_id=STUDENT_ID,
            before={"id_card_front_path": "/data/id-cards/abc.webp"},
        )
    assert stub.added == []
    assert stub.flushes == 0


async def test_add_audit_log_flushes_one_row_and_never_commits() -> None:
    stub = _StubSession()

    entry = await add_audit_log(
        cast(AsyncSession, stub),
        actor_id=ACTOR_ID,
        action=AuditAction.ID_REJECTED,
        target_type=AuditTarget.USER,
        target_id=STUDENT_ID,
        before={"verification_status": VerificationStatus.PENDING},
        after={"verification_status": VerificationStatus.REVOKED},
        reason="Name doesn't match",
    )

    assert stub.added == [entry]
    assert stub.flushes == 1
    assert entry.actor_id == ACTOR_ID
    assert entry.action_type == "ID_REJECTED"
    assert type(entry.action_type) is str
    assert entry.target_type == "user"
    assert entry.target_id == str(STUDENT_ID)
    assert entry.details == {
        "before": {"verification_status": "PENDING"},
        "after": {"verification_status": "REVOKED"},
        "reason": "Name doesn't match",
    }


@pytest.mark.parametrize(
    ("target_id", "stored"),
    [(7, "7"), ("1", "1"), (STUDENT_ID, "1c7a5d2f-3e4b-4c6d-8e9f-a0b1c2d3e4f5")],
)
async def test_add_audit_log_stores_target_ids_as_text(
    target_id: str | int | uuid.UUID, stored: str
) -> None:
    entry = await add_audit_log(
        cast(AsyncSession, _StubSession()),
        actor_id=ACTOR_ID,
        action=AuditAction.VENUE_UPDATED,
        target_type=AuditTarget.VENUE,
        target_id=target_id,
    )
    assert entry.target_id == stored
    assert entry.details == {}


async def test_add_audit_log_rejects_an_unknown_action() -> None:
    stub = _StubSession()
    with pytest.raises(ValueError, match="BLOCK_REMOVED"):
        await add_audit_log(
            cast(AsyncSession, stub),
            actor_id=ACTOR_ID,
            action=cast(AuditAction, "BLOCK_REMOVED"),
            target_type=AuditTarget.ADMIN_BLOCK,
            target_id=STUDENT_ID,
        )
    assert stub.added == []


async def test_add_audit_log_accepts_role_values_in_details() -> None:
    entry = await add_audit_log(
        cast(AsyncSession, _StubSession()),
        actor_id=ACTOR_ID,
        action=AuditAction.STAFF_ROLE_CHANGED,
        target_type=AuditTarget.USER,
        target_id=STUDENT_ID,
        before={"role": Role.VIEW_ONLY},
        after={"role": Role.RECEPTION_ADMIN},
    )
    assert entry.details == {"before": {"role": "view_only"}, "after": {"role": "reception_admin"}}


# --- enqueue_email ------------------------------------------------------------------------


async def test_enqueue_email_flushes_one_pending_row_and_never_commits() -> None:
    stub = _StubSession()

    email = await enqueue_email(
        cast(AsyncSession, stub),
        to_email="Aarav.P1@ahduni.edu.in",
        template=EmailTemplate.BOOKING_CANCELLED_BY_ADMIN,
        payload={
            "first_name": "Aarav",
            "court": "Badminton Court 1",
            "start": datetime(2026, 12, 12, 9, 0, tzinfo=UTC),
            "reason": "Practice",
        },
    )

    assert stub.added == [email]
    assert stub.flushes == 1
    assert email.to_email == "aarav.p1@ahduni.edu.in"
    assert email.template is EmailTemplate.BOOKING_CANCELLED_BY_ADMIN
    assert email.payload == {
        "first_name": "Aarav",
        "court": "Badminton Court 1",
        "start": "2026-12-12T14:30:00+05:30",
        "reason": "Practice",
    }


async def test_enqueue_email_rejects_an_unknown_template() -> None:
    stub = _StubSession()
    with pytest.raises(ValueError, match="BOOKING_CONFIRMED"):
        await enqueue_email(
            cast(AsyncSession, stub),
            to_email="aarav@ahduni.edu.in",
            template=cast(EmailTemplate, "BOOKING_CONFIRMED"),
            payload={},
        )
    assert stub.added == []
