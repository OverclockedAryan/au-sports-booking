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
from sqlalchemy.ext.asyncio import AsyncEngine

import app.models  # noqa: F401  (registers every table on Base.metadata)
from app.db.base import COMPARE_OPTIONS, Base
from tests.conftest import make_alembic_config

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
