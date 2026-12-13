"""Alembic migrations against a real PostgreSQL 16: round trips, extensions, model parity."""

import asyncio
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

import app.models  # noqa: F401  (registers every table on Base.metadata)
from app.db.base import COMPARE_OPTIONS, Base
from tests.conftest import CommittedDb, make_alembic_config
from tests.factories import make_staff

pytestmark = pytest.mark.db


def _model_diff(connection: Connection) -> list[Any]:
    context = MigrationContext.configure(connection, opts=dict(COMPARE_OPTIONS))
    return list(compare_metadata(context, Base.metadata))


def _table_names(connection: Connection) -> set[str]:
    return set(inspect(connection).get_table_names())


async def _current_revision(engine: AsyncEngine) -> str | None:
    async with engine.connect() as conn:
        return await conn.run_sync(
            lambda sync_conn: MigrationContext.configure(sync_conn).get_current_revision()
        )


async def test_btree_gist_extension_is_installed(migrated_engine: AsyncEngine) -> None:
    async with migrated_engine.connect() as conn:
        found = (
            await conn.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'btree_gist'"))
        ).scalar_one_or_none()

    assert found == 1


async def test_models_match_migrations(migrated_engine: AsyncEngine) -> None:
    async with migrated_engine.connect() as conn:
        diff = await conn.run_sync(_model_diff)

    assert diff == []


async def test_every_migration_downgrades_and_upgrades_again(
    migrated_engine: AsyncEngine,
) -> None:
    """``downgrade base`` -> each revision up, one step down, up again -> back at head.

    The session's test database is shared, so ``finally`` always returns it to head: a failure
    here must not leave later tests without tables.
    """
    cfg = make_alembic_config(migrated_engine.url.render_as_string(hide_password=False))
    script = ScriptDirectory.from_config(cfg)
    head = script.get_current_head()
    revisions = list(reversed(list(script.walk_revisions("base", "heads"))))
    assert revisions, "no migrations found"

    try:
        await asyncio.to_thread(command.downgrade, cfg, "base")
        async with migrated_engine.connect() as conn:
            assert await conn.run_sync(_table_names) <= {"alembic_version"}
            btree_gist = (
                await conn.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'btree_gist'"))
            ).scalar_one_or_none()
        assert btree_gist is None
        assert await _current_revision(migrated_engine) is None

        for revision in revisions:
            await asyncio.to_thread(command.upgrade, cfg, revision.revision)
            await asyncio.to_thread(command.downgrade, cfg, "-1")
            await asyncio.to_thread(command.upgrade, cfg, revision.revision)
            assert await _current_revision(migrated_engine) == revision.revision

        assert await _current_revision(migrated_engine) == head
        async with migrated_engine.connect() as conn:
            assert await conn.run_sync(_model_diff) == []
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")


# --- Revision chain and data-carrying round trips ---------------------------------------------

EXPECTED_REVISIONS = [f"{number:04d}" for number in range(1, 14)]


def test_one_linear_chain_with_one_head() -> None:
    """CI's `alembic heads | wc -l` check, plus: ids are their file prefixes, in order."""
    script = ScriptDirectory.from_config(make_alembic_config("postgresql+asyncpg://unused/x_test"))

    assert script.get_heads() == [EXPECTED_REVISIONS[-1]]
    assert script.get_bases() == [EXPECTED_REVISIONS[0]]
    chain = list(reversed(list(script.walk_revisions("base", "heads"))))
    assert [revision.revision for revision in chain] == EXPECTED_REVISIONS
    previous: str | None = None
    for revision in chain:
        assert revision.down_revision == previous
        assert (
            revision.path.replace("\\", "/").rsplit("/", 1)[-1].startswith(f"{revision.revision}_")
        )
        assert not revision.is_merge_point
        previous = revision.revision


async def _audit_rows(engine: AsyncEngine) -> list[tuple[str, str | None]]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text("SELECT action_type, actor_id::text FROM audit_logs ORDER BY action_type")
        )
        return [(row.action_type, row.actor_id) for row in rows]


async def _insert_audit(engine: AsyncEngine, actor_id: str | None, action: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO audit_logs (actor_id, action_type, target_type, target_id) "
                "VALUES (CAST(:actor AS uuid), :action, 'user', '1')"
            ),
            {"actor": actor_id, "action": action},
        )


@pytest.mark.slow
async def test_downgrading_0009_with_a_system_action_fails_and_changes_nothing(
    committed_db: CommittedDb,
) -> None:
    """System rows (NULL actor) can't be deleted, so 0009's downgrade must fail as a whole."""
    engine = committed_db.engine
    cfg = make_alembic_config(engine.url.render_as_string(hide_password=False))
    await _insert_audit(engine, None, "STAFF_BOOTSTRAPPED")

    try:
        with pytest.raises(IntegrityError) as excinfo:
            await asyncio.to_thread(command.downgrade, cfg, "0008")
        # not_null_violation, raised by ALTER COLUMN ... SET NOT NULL.
        assert getattr(excinfo.value.orig, "sqlstate", None) == "23502"
        assert await _current_revision(engine) == "0009"
        assert await _audit_rows(engine) == [("STAFF_BOOTSTRAPPED", None)]
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")


@pytest.mark.slow
async def test_0009_round_trip_keeps_audit_rows_and_the_append_only_trigger(
    committed_db: CommittedDb,
) -> None:
    engine = committed_db.engine
    cfg = make_alembic_config(engine.url.render_as_string(hide_password=False))
    async with committed_db.session() as setup:
        staff = await make_staff(setup)
        await setup.commit()
    await _insert_audit(engine, str(staff.id), "STAFF_ADDED")

    try:
        await asyncio.to_thread(command.downgrade, cfg, "0008")
        assert await _current_revision(engine) == "0008"
        await asyncio.to_thread(command.upgrade, cfg, "0009")
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")

    assert await _audit_rows(engine) == [("STAFF_ADDED", str(staff.id))]
    async with engine.connect() as conn:
        with pytest.raises(DBAPIError) as excinfo:
            await conn.execute(text("DELETE FROM audit_logs"))
        await conn.rollback()
    assert getattr(excinfo.value.orig, "sqlstate", None) == "42501"
    # The system-action rows 0009 allows are accepted again after the round trip.
    await _insert_audit(engine, None, "SUPER_ADMIN_GRANTED_CLI")
    assert len(await _audit_rows(engine)) == 2


# --- 0012: id_approver_roles CHECK (#45) -----------------------------------------------------


@pytest.mark.slow
@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("{super_admin,super_admin}", ["super_admin"]),
        ("{super_admin,reception_admin,reception_admin}", ["super_admin", "reception_admin"]),
        ("{{super_admin},{reception_admin}}", ["super_admin", "reception_admin"]),
        # Already valid under the new CHECK: left exactly as it was.
        ("{reception_admin,super_admin}", ["reception_admin", "super_admin"]),
        ("{super_admin}", ["super_admin"]),
    ],
)
async def test_0012_rewrites_approver_lists_only_the_old_check_allowed(
    committed_db: CommittedDb, stored: str, expected: list[str]
) -> None:
    """A repeated role or a nested array passed the 0007 CHECK; 0012 rewrites such a list to the
    roles it meant before tightening the CHECK, so the upgrade cannot fail on it."""
    engine = committed_db.engine
    cfg = make_alembic_config(engine.url.render_as_string(hide_password=False))
    revision = ScriptDirectory.from_config(cfg).get_revision("0012")
    assert revision is not None
    before = revision.down_revision
    assert isinstance(before, str)

    try:
        await asyncio.to_thread(command.downgrade, cfg, before)
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO system_settings (id, id_approver_roles) "
                    "VALUES (1, CAST(:roles AS text)::text[])"
                ),
                {"roles": stored},
            )
        await asyncio.to_thread(command.upgrade, cfg, "0012")
        async with engine.connect() as conn:
            roles = (
                await conn.execute(text("SELECT id_approver_roles FROM system_settings"))
            ).scalar_one()
        assert roles == expected
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")
