"""Least-privilege PostgreSQL roles (#11): the app role reads and writes rows, nothing more.

Needs a database prepared like production: roles from deploy/postgres/init/01-roles.sh, then
`alembic upgrade head` as the owner role. CI does this in a separate database (`au_sports`), so
fixtures that recreate schema public in the test database never wipe these grants.
  TEST_APP_DATABASE_URL    the app role (DB_APP_USER)
  TEST_OWNER_DATABASE_URL  the owner role (DB_OWNER_USER), same database
Skipped locally when either is unset; fails in CI (CI=true).
"""

import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import column, delete, func, insert, make_url, select, table, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

pytestmark = pytest.mark.db

INSUFFICIENT_PRIVILEGE = "42501"
PUBLIC_TABLES = "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'public'"


def _required_url(name: str) -> str:
    url = os.environ.get(name, "").strip()
    if url:
        return url
    message = f"{name} is not set; needs the roles from deploy/postgres/init/01-roles.sh."
    if os.environ.get("CI", "").strip().lower() == "true":
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture
def app_url() -> str:
    return _required_url("TEST_APP_DATABASE_URL")


@pytest.fixture
def owner_url() -> str:
    return _required_url("TEST_OWNER_DATABASE_URL")


def _username(url: str) -> str:
    username = make_url(url).username
    assert username, "database URL has no user name"
    return username


@asynccontextmanager
async def _engine(url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        yield engine
    finally:
        await engine.dispose()


@asynccontextmanager
async def _later_migration_table(owner: AsyncEngine) -> AsyncIterator[str]:
    """Create a table as the owner role, as a later migration would, and drop it afterwards."""
    name = f"privilege_probe_{uuid.uuid4().hex[:12]}"
    async with owner.begin() as conn:
        await conn.execute(text(f'CREATE TABLE "{name}" (id bigserial PRIMARY KEY, note text)'))
    try:
        yield name
    finally:
        async with owner.begin() as conn:
            await conn.execute(text(f'DROP TABLE IF EXISTS "{name}"'))


async def _failure_sqlstate(engine: AsyncEngine, sql: str) -> str | None:
    """Run `sql` in its own rolled-back transaction; return the SQLSTATE it failed with."""
    async with engine.connect() as conn:
        try:
            await conn.execute(text(sql))
        except DBAPIError as exc:
            sqlstate = getattr(exc.orig, "sqlstate", None)
            return sqlstate if isinstance(sqlstate, str) else "unknown"
        finally:
            await conn.rollback()
    return None


async def test_roles_are_plain_login_roles_with_app_timeouts(app_url: str, owner_url: str) -> None:
    app_user, owner_user = _username(app_url), _username(owner_url)
    assert app_user != owner_user

    async with _engine(app_url) as app, app.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolcanlogin, "
                    "rolreplication, rolbypassrls FROM pg_catalog.pg_roles "
                    "WHERE rolname IN (:app_user, :owner_user)"
                ),
                {"app_user": app_user, "owner_user": owner_user},
            )
        ).all()
        statement_timeout = (await conn.execute(text("SHOW statement_timeout"))).scalar_one()
        idle_timeout = (
            await conn.execute(text("SHOW idle_in_transaction_session_timeout"))
        ).scalar_one()

    assert {row.rolname for row in rows} == {app_user, owner_user}
    for row in rows:
        assert row.rolcanlogin, row.rolname
        assert not (
            row.rolsuper
            or row.rolcreatedb
            or row.rolcreaterole
            or row.rolreplication
            or row.rolbypassrls
        ), row.rolname
    assert statement_timeout == "15s"
    assert idle_timeout == "30s"


async def test_owner_role_owns_database_schema_and_migrated_tables(owner_url: str) -> None:
    owner_user = _username(owner_url)

    async with _engine(owner_url) as owner, owner.connect() as conn:
        database_owner = (
            await conn.execute(
                text(
                    "SELECT pg_get_userbyid(datdba) FROM pg_catalog.pg_database "
                    "WHERE datname = current_database()"
                )
            )
        ).scalar_one()
        schema_owner = (
            await conn.execute(
                text(
                    "SELECT pg_get_userbyid(nspowner) FROM pg_catalog.pg_namespace "
                    "WHERE nspname = 'public'"
                )
            )
        ).scalar_one()
        result = await conn.execute(
            text(
                "SELECT tablename, tableowner FROM pg_catalog.pg_tables WHERE schemaname = 'public'"
            )
        )
        table_owners = {row.tablename: row.tableowner for row in result}

    assert database_owner == owner_user
    assert schema_owner == owner_user
    # `alembic upgrade head` always creates alembic_version: proof that migrations ran.
    assert "alembic_version" in table_owners
    assert set(table_owners.values()) == {owner_user}


async def test_app_role_cannot_create_tables_or_schemas(app_url: str) -> None:
    async with _engine(app_url) as app:
        for sql in (
            "CREATE TABLE privilege_probe_denied (id int)",
            "CREATE TEMPORARY TABLE privilege_probe_denied (id int)",
            "CREATE SCHEMA privilege_probe_denied",
        ):
            assert await _failure_sqlstate(app, sql) == INSUFFICIENT_PRIVILEGE, sql


async def test_app_role_cannot_alter_truncate_or_drop_any_table(
    app_url: str, owner_url: str
) -> None:
    async with (
        _engine(owner_url) as owner,
        _later_migration_table(owner) as later_table,
        _engine(app_url) as app,
    ):
        async with app.connect() as conn:
            tables = list((await conn.execute(text(PUBLIC_TABLES))).scalars())
        assert {"alembic_version", later_table} <= set(tables)

        for name in tables:
            for sql in (
                f'ALTER TABLE "{name}" ADD COLUMN privilege_probe int',
                f'TRUNCATE TABLE "{name}"',
                f'DROP TABLE "{name}"',
            ):
                assert await _failure_sqlstate(app, sql) == INSUFFICIENT_PRIVILEGE, sql


async def test_default_privileges_cover_tables_from_later_migrations(
    app_url: str, owner_url: str
) -> None:
    async with (
        _engine(owner_url) as owner,
        _later_migration_table(owner) as name,
        _engine(app_url) as app,
    ):
        probe = table(name, column("id"), column("note"))
        async with app.begin() as conn:
            # bigserial: the insert also needs USAGE on the owner's sequence.
            new_id = (
                await conn.execute(insert(probe).values(note="inserted").returning(probe.c.id))
            ).scalar_one()
            await conn.execute(update(probe).where(probe.c.id == new_id).values(note="updated"))
            note = (
                await conn.execute(select(probe.c.note).where(probe.c.id == new_id))
            ).scalar_one()
            await conn.execute(delete(probe).where(probe.c.id == new_id))
            remaining = (await conn.execute(select(func.count()).select_from(probe))).scalar_one()

    assert note == "updated"
    assert remaining == 0
