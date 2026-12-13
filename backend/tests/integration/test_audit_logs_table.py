"""audit_logs table: append-only trigger, actor foreign key, indexes and add_audit_log() (#18)."""

import asyncio
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Any

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import selectinload

from app.models import AuditLog, User
from app.models.enums import AuditAction, AuditTarget, Role, VerificationStatus
from app.repositories.audit_logs import add_audit_log
from tests.conftest import make_alembic_config
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db

INSUFFICIENT_PRIVILEGE = "42501"
ORIGINAL_DETAILS = {"before": {"capacity": 2}, "after": {"capacity": 4}}


@asynccontextmanager
async def expect_append_only(session: AsyncSession) -> AsyncIterator[None]:
    """Assert that the block (followed by a flush) is refused by ``trg_audit_logs_append_only``.

    The error aborts the transaction, so the session is rolled back to its last SAVEPOINT; rows
    committed earlier in the test stay.
    """
    with pytest.raises(DBAPIError) as excinfo:
        yield
        await session.flush()
    await session.rollback()
    assert getattr(excinfo.value.orig, "sqlstate", None) == INSUFFICIENT_PRIVILEGE
    assert "audit_logs is append-only" in str(excinfo.value.orig)


async def _add_staff(session: AsyncSession) -> User:
    staff = User(
        email="sonia.mehta@ahduni.edu.in",
        full_name="Sonia Mehta",
        role=Role.SUPER_ADMIN,
        verification_status=VerificationStatus.APPROVED,
    )
    session.add(staff)
    await session.flush()
    return staff


async def _committed_entry(session: AsyncSession) -> AuditLog:
    """A staff member and one audit row, committed so a failing statement keeps them."""
    staff = await _add_staff(session)
    entry = await add_audit_log(
        session,
        actor_id=staff.id,
        action=AuditAction.VENUE_UPDATED,
        target_type=AuditTarget.VENUE,
        target_id=3,
        before={"capacity": 2},
        after={"capacity": 4},
    )
    await session.commit()
    return entry


async def _stored_details(session: AsyncSession, entry_id: uuid.UUID) -> object:
    return (
        await session.execute(
            text("SELECT details FROM audit_logs WHERE id = :id"), {"id": entry_id}
        )
    ).scalar_one()


# --- Append-only --------------------------------------------------------------------------


async def test_insert_is_allowed(db_session: AsyncSession) -> None:
    staff = await _add_staff(db_session)

    await db_session.execute(
        text(
            "INSERT INTO audit_logs (actor_id, action_type, target_type, target_id, details) "
            "VALUES (:actor_id, 'SETTINGS_UPDATED', 'system_settings', '1', "
            """'{"before": {"no_show_after_mins": 10}, "after": {"no_show_after_mins": 15}}')"""
        ),
        {"actor_id": staff.id},
    )

    entry = (await db_session.execute(select(AuditLog))).scalar_one()
    assert entry.id is not None
    assert entry.actor_id == staff.id
    assert entry.created_at.tzinfo is not None
    assert entry.details == {
        "before": {"no_show_after_mins": 10},
        "after": {"no_show_after_mins": 15},
    }


async def test_update_is_rejected_even_for_the_table_owner(db_session: AsyncSession) -> None:
    entry = await _committed_entry(db_session)
    entry_id = entry.id
    # CI connects as the superuser that ran the migrations, so it owns the table.
    owner, current = (
        await db_session.execute(
            text("SELECT tableowner, current_user FROM pg_tables WHERE tablename = 'audit_logs'")
        )
    ).one()
    assert owner == current

    async with expect_append_only(db_session):
        await db_session.execute(text("UPDATE audit_logs SET details = '{}'"))

    assert await _stored_details(db_session, entry_id) == ORIGINAL_DETAILS


async def test_delete_is_rejected(db_session: AsyncSession) -> None:
    entry = await _committed_entry(db_session)
    entry_id = entry.id

    async with expect_append_only(db_session):
        await db_session.execute(text("DELETE FROM audit_logs"))

    assert await _stored_details(db_session, entry_id) == ORIGINAL_DETAILS


async def test_orm_update_and_delete_are_rejected(db_session: AsyncSession) -> None:
    entry = await _committed_entry(db_session)
    entry_id = entry.id

    async with expect_append_only(db_session):
        entry.details = {}

    entry = await db_session.get_one(AuditLog, entry_id)
    async with expect_append_only(db_session):
        await db_session.delete(entry)

    assert await _stored_details(db_session, entry_id) == ORIGINAL_DETAILS


async def test_append_only_trigger_definition(db_session: AsyncSession) -> None:
    rows = (
        await db_session.execute(
            text(
                "SELECT event_manipulation, action_timing, action_orientation, action_statement "
                "FROM information_schema.triggers "
                "WHERE trigger_name = 'trg_audit_logs_append_only' "
                "AND event_object_table = 'audit_logs'"
            )
        )
    ).all()

    assert {row.event_manipulation for row in rows} == {"UPDATE", "DELETE"}
    assert {(row.action_timing, row.action_orientation) for row in rows} == {("BEFORE", "ROW")}
    for row in rows:
        assert re.fullmatch(
            r"EXECUTE FUNCTION (public\.)?audit_logs_append_only\(\)", row.action_statement
        )


# --- Columns, foreign key and values ------------------------------------------------------


async def test_no_check_constraints_so_new_actions_need_no_migration(
    db_session: AsyncSession,
) -> None:
    checks = (
        await db_session.execute(
            text(
                "SELECT count(*) FROM pg_constraint "
                "WHERE conrelid = 'audit_logs'::regclass AND contype = 'c'"
            )
        )
    ).scalar_one()
    assert checks == 0

    staff = await _add_staff(db_session)
    await db_session.execute(
        text(
            "INSERT INTO audit_logs (actor_id, action_type, target_type, target_id) "
            "VALUES (:actor_id, 'SOMETHING_NEW', 'something_else', '42')"
        ),
        {"actor_id": staff.id},
    )

    entry = (await db_session.execute(select(AuditLog))).scalar_one()
    assert (entry.action_type, entry.target_type, entry.target_id) == (
        "SOMETHING_NEW",
        "something_else",
        "42",
    )
    assert entry.details == {}


async def test_deleting_the_actor_is_restricted(db_session: AsyncSession) -> None:
    entry = await _committed_entry(db_session)
    actor_id = entry.actor_id

    async with expect_violation(db_session, "fk_audit_logs_actor_id_users"):
        await db_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": actor_id})


async def test_details_round_trip_dates_uuids_and_enums_as_strings(
    db_session: AsyncSession,
) -> None:
    staff = await _add_staff(db_session)
    block_date = date(2026, 12, 14)
    starts_at = datetime(2026, 12, 14, 10, 30, tzinfo=UTC)
    series_id = uuid.uuid4()

    entry = await add_audit_log(
        db_session,
        actor_id=staff.id,
        action=AuditAction.BLOCK_CREATED,
        target_type=AuditTarget.BLOCK_SERIES,
        target_id=series_id,
        after={
            "block_date": block_date,
            "start_time": starts_at,
            "recurrence_group_id": series_id,
            "created_by_role": Role.SUPER_ADMIN,
            "venue_id": 1,
        },
        reason="Practice",
    )
    await db_session.commit()
    entry_id = entry.id
    db_session.expunge_all()

    row = (
        await db_session.execute(
            text(
                "SELECT target_id, details, "
                "jsonb_typeof(details->'after'->'block_date') AS block_date_type, "
                "jsonb_typeof(details->'after'->'start_time') AS start_time_type, "
                "jsonb_typeof(details->'after'->'recurrence_group_id') AS group_type, "
                "jsonb_typeof(details->'after'->'created_by_role') AS role_type, "
                "jsonb_typeof(details->'after'->'venue_id') AS venue_type "
                "FROM audit_logs WHERE id = :id"
            ),
            {"id": entry_id},
        )
    ).one()

    assert (row.block_date_type, row.start_time_type, row.group_type, row.role_type) == (
        "string",
        "string",
        "string",
        "string",
    )
    assert row.venue_type == "number"
    assert row.target_id == str(series_id)
    after = row.details["after"]
    assert date.fromisoformat(after["block_date"]) == block_date
    assert datetime.fromisoformat(after["start_time"]) == starts_at
    assert after["start_time"] == "2026-12-14T16:00:00+05:30"  # stored in IST
    assert uuid.UUID(after["recurrence_group_id"]) == series_id
    assert Role(after["created_by_role"]) is Role.SUPER_ADMIN
    assert row.details["reason"] == "Practice"


async def test_actor_relationship(db_session: AsyncSession) -> None:
    await _committed_entry(db_session)
    db_session.expunge_all()

    entry = (
        await db_session.execute(select(AuditLog).options(selectinload(AuditLog.actor)))
    ).scalar_one()
    assert entry.actor is not None
    assert entry.actor.email == "sonia.mehta@ahduni.edu.in"
    assert entry.target_type == AuditTarget.VENUE
    assert entry.target_id == "3"


# --- Indexes and migration ----------------------------------------------------------------


def _normalize_indexdef(indexdef: str) -> str:
    without_casts = re.sub(r"::(character varying|text)", "", indexdef)
    return " ".join(without_casts.replace("(", " ").replace(")", " ").split())


@pytest.mark.parametrize(
    ("index", "expected_tail"),
    [
        ("idx_audit_logs_created", "USING btree created_at DESC"),
        ("idx_audit_logs_actor_action", "USING btree actor_id, action_type"),
    ],
)
async def test_indexes(db_session: AsyncSession, index: str, expected_tail: str) -> None:
    indexdef = (
        await db_session.execute(
            text("SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' AND indexname = :n"),
            {"n": index},
        )
    ).scalar_one()

    normalized = _normalize_indexdef(indexdef)
    assert re.search(r" ON (public\.)?audit_logs USING ", normalized)
    assert normalized.endswith(expected_tail)


async def test_downgrade_drops_the_tables_trigger_and_function(
    migrated_engine: AsyncEngine,
) -> None:
    cfg = make_alembic_config(migrated_engine.url.render_as_string(hide_password=False))
    revision = ScriptDirectory.from_config(cfg).get_revision("0008")
    assert revision is not None
    previous = revision.down_revision
    assert isinstance(previous, str)

    try:
        await asyncio.to_thread(command.downgrade, cfg, previous)
        async with migrated_engine.connect() as conn:
            tables = await conn.run_sync(
                lambda sync_conn: set(inspect(sync_conn).get_table_names())
            )
            function_gone = (
                await conn.execute(
                    text("SELECT to_regprocedure('audit_logs_append_only()') IS NULL")
                )
            ).scalar_one()
            triggers = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM pg_trigger "
                        "WHERE tgname = 'trg_audit_logs_append_only'"
                    )
                )
            ).scalar_one()
        assert "audit_logs" not in tables
        assert "email_outbox" not in tables
        assert "users" in tables
        assert function_gone is True
        assert triggers == 0
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")


# --- Attacks --------------------------------------------------------------------------------


async def test_a_nul_character_in_details_is_refused_before_the_flush(
    db_session: AsyncSession,
) -> None:
    # JSONB cannot hold U+0000: at flush asyncpg would fail with SQLSTATE 22P05 and abort the
    # caller's whole transaction. The repository refuses it first and adds nothing.
    staff = await _add_staff(db_session)

    with pytest.raises(ValueError, match="NUL"):
        await add_audit_log(
            db_session,
            actor_id=staff.id,
            action=AuditAction.BLOCK_CREATED,
            target_type=AuditTarget.ADMIN_BLOCK,
            target_id=uuid.uuid4(),
            after={"reason": "WSP\x00"},
        )

    # The transaction is still usable and nothing was written.
    assert (await db_session.scalar(select(AuditLog.id).limit(1))) is None
    assert len(db_session.new) == 0


@pytest.mark.parametrize(
    "details",
    [
        {"reason": "\u202eRTL override \u0007 bell \U0001f3f8 emoji"},
        {"deep": [[[[[[[[[[{"level": 10}]]]]]]]]]]},
        {"reason": "x" * 100_000},
        {"quote": "'; DROP TABLE audit_logs; --"},
    ],
)
async def test_odd_details_round_trip_unchanged(
    db_session: AsyncSession, details: dict[str, Any]
) -> None:
    staff = await _add_staff(db_session)

    entry = await add_audit_log(
        db_session,
        actor_id=staff.id,
        action=AuditAction.SETTINGS_UPDATED,
        target_type=AuditTarget.SYSTEM_SETTINGS,
        target_id=1,
        **details,
    )

    assert await _stored_details(db_session, entry.id) == details
    assert (await db_session.scalar(text("SELECT count(*) FROM audit_logs"))) == 1


async def test_a_target_id_longer_than_64_characters_is_rejected(
    db_session: AsyncSession,
) -> None:
    staff = await _add_staff(db_session)

    with pytest.raises(DBAPIError) as excinfo:
        await add_audit_log(
            db_session,
            actor_id=staff.id,
            action=AuditAction.SPORT_UPDATED,
            target_type=AuditTarget.SPORT,
            target_id="9" * 65,
        )
    await db_session.rollback()
    # string_data_right_truncation: VARCHAR(64) is never silently cut.
    assert getattr(excinfo.value.orig, "sqlstate", None) == "22001"


async def test_an_unknown_actor_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "fk_audit_logs_actor_id_users"):
        await add_audit_log(
            db_session,
            actor_id=uuid.uuid4(),
            action=AuditAction.SPORT_UPDATED,
            target_type=AuditTarget.SPORT,
            target_id=1,
        )


async def test_update_that_changes_nothing_is_still_rejected(db_session: AsyncSession) -> None:
    entry_id = (await _committed_entry(db_session)).id

    async with expect_append_only(db_session):
        await db_session.execute(
            text("UPDATE audit_logs SET details = details WHERE id = :id"), {"id": entry_id}
        )


async def test_delete_of_no_rows_is_harmless(db_session: AsyncSession) -> None:
    # A row trigger fires per row, so a DELETE that matches nothing succeeds and removes nothing.
    entry = await _committed_entry(db_session)

    result = await db_session.execute(
        text("DELETE FROM audit_logs WHERE id = :id"), {"id": uuid.uuid4()}
    )

    assert result.rowcount == 0  # type: ignore[attr-defined]
    assert (await db_session.scalar(text("SELECT count(*) FROM audit_logs"))) == 1
    assert await _stored_details(db_session, entry.id) == ORIGINAL_DETAILS


async def test_insert_on_conflict_do_update_cannot_rewrite_a_row(
    db_session: AsyncSession,
) -> None:
    entry_id = (await _committed_entry(db_session)).id

    async with expect_append_only(db_session):
        await db_session.execute(
            text(
                "INSERT INTO audit_logs (id, action_type, target_type, target_id) "
                "VALUES (:id, 'X', 'venue', '3') "
                "ON CONFLICT (id) DO UPDATE SET details = '{\"tampered\": true}'"
            ),
            {"id": entry_id},
        )
    assert await _stored_details(db_session, entry_id) == ORIGINAL_DETAILS
