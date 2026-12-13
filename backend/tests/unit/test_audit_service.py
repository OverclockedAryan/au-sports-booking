"""Audit helper without a database: changed_fields, serialisation, redaction, request id (#32)."""

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from unittest.mock import MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.request_id import request_id_var
from app.models.audit_log import AuditLog
from app.models.enums import AuditAction, AuditTarget, Role, VerificationStatus
from app.models.user import User
from app.services.audit import (
    AuditEntry,
    changed_fields,
    record_audit,
    record_audit_batch,
)

ACTOR_ID = uuid.UUID("0b6f4c1e-2d3a-4b5c-9d8e-7f6a5b4c3d2e")
TARGET_ID = uuid.UUID("5d1e7a90-3b2c-4f68-8a14-c9e0d7b6a512")


def _session() -> MagicMock:
    """An AsyncSession double: ``add`` is sync, ``flush`` is awaitable."""
    return MagicMock(spec=AsyncSession)


def _staff() -> User:
    return User(
        id=ACTOR_ID,
        email="sonia.mehta@ahduni.edu.in",
        full_name="Sonia Mehta",
        role=Role.SUPER_ADMIN,
        verification_status=VerificationStatus.APPROVED,
    )


@pytest.fixture
def request_id() -> Iterator[str]:
    token = request_id_var.set("req-0123456789")
    try:
        yield "req-0123456789"
    finally:
        request_id_var.reset(token)


def test_changed_fields_keeps_only_what_changed() -> None:
    before = {"capacity": 2, "name": "Court 1", "is_open": True}
    after = {"capacity": 4, "name": "Court 1", "is_open": True}

    assert changed_fields(before, after) == ({"capacity": 2}, {"capacity": 4})


def test_changed_fields_with_no_change_is_empty() -> None:
    assert changed_fields({"a": 1}, {"a": 1}) == ({}, {})


def test_changed_fields_keeps_a_key_on_the_side_that_has_it() -> None:
    assert changed_fields({"old": 1}, {"new": 2}) == ({"old": 1}, {"new": 2})


def test_changed_fields_treats_an_enum_and_its_value_as_equal() -> None:
    before = {"status": VerificationStatus.PENDING}
    after = {"status": "PENDING"}

    assert changed_fields(before, after) == ({}, {})


def test_changed_fields_keeps_none_to_value_changes() -> None:
    assert changed_fields({"reason": None}, {"reason": "fake ID"}) == (
        {"reason": None},
        {"reason": "fake ID"},
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (1, True),
        (0, False),
        (True, 1),
        ([1, 0], [True, False]),
        ({"open": 1}, {"open": True}),
    ],
)
def test_changed_fields_keeps_a_change_between_a_bool_and_a_number(
    old: object, new: object
) -> None:
    # JSON true and 1 are different stored values ('true'::jsonb <> '1'::jsonb), so this is a
    # change even though True == 1 in Python.
    assert changed_fields({"value": old}, {"value": new}) == ({"value": old}, {"value": new})


@pytest.mark.parametrize(
    ("old", "new"),
    [(1, 1.0), (2.5, 2.5), ([1, {"a": 0}], [1.0, {"a": 0.0}]), (True, True), (None, None)],
)
def test_changed_fields_treats_equal_json_numbers_as_unchanged(old: object, new: object) -> None:
    # JSONB compares numbers by value ('1'::jsonb = '1.0'::jsonb).
    assert changed_fields({"value": old}, {"value": new}) == ({}, {})


async def test_record_audit_adds_a_row_to_the_callers_session() -> None:
    session = _session()

    row = await record_audit(
        session,
        actor=_staff(),
        action=AuditAction.ID_APPROVED,
        target_type=AuditTarget.USER,
        target_id=TARGET_ID,
        before={"verification_status": "PENDING"},
        after={"verification_status": "APPROVED"},
    )

    assert isinstance(row, AuditLog)
    session.add.assert_called_once_with(row)
    session.flush.assert_awaited_once()
    session.commit.assert_not_called()
    assert row.actor_id == ACTOR_ID
    assert row.action_type == "ID_APPROVED"
    assert row.target_type == "user"
    assert row.target_id == str(TARGET_ID)
    assert row.details == {
        "before": {"verification_status": "PENDING"},
        "after": {"verification_status": "APPROVED"},
    }


async def test_record_audit_without_an_actor_is_a_system_action() -> None:
    row = await record_audit(
        _session(),
        actor=None,
        action=AuditAction.STAFF_BOOTSTRAPPED,
        target_type=AuditTarget.USER,
        target_id=TARGET_ID,
    )

    assert row.actor_id is None
    assert row.details == {}


async def test_record_audit_serialises_dates_uuids_and_enums() -> None:
    row = await record_audit(
        _session(),
        actor=_staff(),
        action=AuditAction.SETTINGS_UPDATED,
        target_type=AuditTarget.SYSTEM_SETTINGS,
        target_id=1,
        before={"verified_until": date(2027, 6, 30), "role": Role.STUDENT},
        after={"approved_by": TARGET_ID},
        extra={"effective_at": datetime(2026, 12, 14, 0, 0, tzinfo=UTC)},
    )

    assert row.target_id == "1"
    assert row.details == {
        "before": {"verified_until": "2027-06-30", "role": "student"},
        "after": {"approved_by": str(TARGET_ID)},
        "effective_at": "2026-12-14T05:30:00+05:30",
    }


async def test_record_audit_adds_the_request_id(request_id: str) -> None:
    row = await record_audit(
        _session(),
        actor=_staff(),
        action=AuditAction.BLOCK_DELETED,
        target_type=AuditTarget.ADMIN_BLOCK,
        target_id=TARGET_ID,
        extra={"reason": "duplicate"},
    )

    assert row.details == {"reason": "duplicate", "request_id": request_id}


async def test_record_audit_leaves_out_the_request_id_outside_a_request() -> None:
    row = await record_audit(
        _session(),
        actor=None,
        action=AuditAction.SUPER_ADMIN_GRANTED_CLI,
        target_type=AuditTarget.USER,
        target_id=TARGET_ID,
    )

    assert "request_id" not in row.details


@pytest.mark.parametrize(
    "key", ["id_card_front_path", "id_card_back_path", "access_token", "Cookie", "csrf_token"]
)
async def test_record_audit_refuses_secrets_and_id_photo_paths(key: str) -> None:
    session = _session()

    with pytest.raises(ValueError, match="never written"):
        await record_audit(
            session,
            actor=_staff(),
            action=AuditAction.ID_PHOTOS_DELETED,
            target_type=AuditTarget.USER,
            target_id=TARGET_ID,
            after={key: "secret-value"},
        )

    session.add.assert_not_called()


async def test_record_audit_stores_photo_state_not_paths() -> None:
    row = await record_audit(
        _session(),
        actor=_staff(),
        action=AuditAction.ID_PHOTOS_DELETED,
        target_type=AuditTarget.USER,
        target_id=TARGET_ID,
        before={"photos": "present"},
        after={"photos": "deleted"},
    )

    assert row.details == {"before": {"photos": "present"}, "after": {"photos": "deleted"}}


@pytest.mark.parametrize("key", ["request_id", "before", "action", "session"])
async def test_record_audit_rejects_reserved_extra_keys(key: str) -> None:
    with pytest.raises(ValueError, match="reserved"):
        await record_audit(
            _session(),
            actor=_staff(),
            action=AuditAction.SPORT_CREATED,
            target_type=AuditTarget.SPORT,
            target_id=1,
            extra={key: "x"},
        )


async def test_record_audit_batch_writes_one_row_per_target_with_a_shared_batch_id() -> None:
    session = _session()
    other_id = uuid.UUID("9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d")
    batch_id = uuid.UUID("11111111-2222-4333-8444-555555555555")

    rows = await record_audit_batch(
        session,
        actor=_staff(),
        action=AuditAction.ID_BULK_APPROVED,
        target_type=AuditTarget.USER,
        entries=[
            AuditEntry(TARGET_ID, before={"verification_status": "PENDING"}),
            AuditEntry(other_id, after={"verification_status": "APPROVED"}),
        ],
        extra={"count": 2},
        batch_id=batch_id,
    )

    assert [row.target_id for row in rows] == [str(TARGET_ID), str(other_id)]
    assert session.add.call_count == 2
    assert [row.details["batch_id"] for row in rows] == [str(batch_id)] * 2
    assert rows[0].details["before"] == {"verification_status": "PENDING"}
    assert rows[1].details["after"] == {"verification_status": "APPROVED"}
    assert all(row.details["count"] == 2 for row in rows)


async def test_record_audit_batch_generates_one_batch_id_for_all_rows() -> None:
    rows = await record_audit_batch(
        _session(),
        actor=_staff(),
        action=AuditAction.ID_BULK_APPROVED,
        target_type=AuditTarget.USER,
        entries=[AuditEntry(1), AuditEntry(2), AuditEntry(3)],
    )

    batch_ids = {row.details["batch_id"] for row in rows}
    assert len(batch_ids) == 1
    assert uuid.UUID(str(batch_ids.pop())).version == 4


# --- target_label (#71) -------------------------------------------------------------------------


async def test_record_audit_stores_a_trimmed_target_label() -> None:
    row = await record_audit(
        _session(),
        actor=_staff(),
        action=AuditAction.STAFF_REMOVED,
        target_type=AuditTarget.USER,
        target_id=TARGET_ID,
        before={"role": Role.VIEW_ONLY},
        extra={"deleted": True},
        target_label="  kunal.shah@ahduni.edu.in ",
    )

    assert row.details == {
        "before": {"role": "view_only"},
        "deleted": True,
        "target_label": "kunal.shah@ahduni.edu.in",
    }


async def test_record_audit_without_a_target_label_stores_none() -> None:
    row = await record_audit(
        _session(),
        actor=_staff(),
        action=AuditAction.SPORT_CREATED,
        target_type=AuditTarget.SPORT,
        target_id=1,
    )

    assert "target_label" not in row.details


@pytest.mark.parametrize("label", ["", "   ", "x" * 201])
async def test_record_audit_refuses_a_blank_or_long_target_label(label: str) -> None:
    session = _session()

    with pytest.raises(ValueError, match="target_label"):
        await record_audit(
            session,
            actor=_staff(),
            action=AuditAction.BLOCK_DELETED,
            target_type=AuditTarget.ADMIN_BLOCK,
            target_id=TARGET_ID,
            target_label=label,
        )

    session.add.assert_not_called()


async def test_target_label_cannot_be_smuggled_through_extra() -> None:
    with pytest.raises(ValueError, match="reserved"):
        await record_audit(
            _session(),
            actor=_staff(),
            action=AuditAction.BLOCK_DELETED,
            target_type=AuditTarget.ADMIN_BLOCK,
            target_id=TARGET_ID,
            extra={"target_label": "Badminton Court 1"},
        )


async def test_record_audit_batch_keeps_each_entrys_target_label() -> None:
    rows = await record_audit_batch(
        _session(),
        actor=_staff(),
        action=AuditAction.BLOCK_DELETED,
        target_type=AuditTarget.ADMIN_BLOCK,
        entries=[AuditEntry(1, target_label="Table 1"), AuditEntry(2)],
    )

    assert rows[0].details["target_label"] == "Table 1"
    assert "target_label" not in rows[1].details
