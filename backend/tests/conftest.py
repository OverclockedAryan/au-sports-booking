"""Shared pytest fixtures for backend unit and integration tests.

Database tests: mark them ``@pytest.mark.db`` (or ``pytestmark = pytest.mark.db``) and use
``db_session``. They run against ``TEST_DATABASE_URL`` (default below), migrated with the real
Alembic migrations once per session. Locally they are skipped when PostgreSQL is unreachable; in
CI (``CI=true``) they fail instead.
"""

import asyncio
import functools
import os
from argparse import Namespace
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import AppConfig, get_config

# Fake URLs for AppConfig unit tests; nothing connects to them.
TEST_DATABASE_URL = "postgresql+asyncpg://au_sports_app:test-pass@localhost:5432/au_sports_test"
TEST_MIGRATION_URL = "postgresql+asyncpg://au_sports_owner:test-pass@localhost:5432/au_sports_test"
TEST_JWT_SECRET = "test-jwt-secret-that-is-longer-than-32-bytes-0123456789"  # noqa: S105

# Real database for `db` tests, overridable with the TEST_DATABASE_URL environment variable.
DEFAULT_DB_TEST_URL = "postgresql+asyncpg://postgres:postgres@localhost:5432/au_sports_test"
BACKEND_DIR = Path(__file__).resolve().parent.parent


def make_test_config(**overrides: object) -> AppConfig:
    """Build a valid AppConfig for unit tests without reading local .env files."""
    defaults: dict[str, object] = {
        "APP_ENV": "test",
        "LOG_LEVEL": "INFO",
        "DATABASE_URL": SecretStr(TEST_DATABASE_URL),
        "JWT_SECRET": SecretStr(TEST_JWT_SECRET),
    }
    defaults.update(overrides)
    return AppConfig(_env_file=None, **defaults)  # type: ignore[arg-type]


def make_prod_config(**overrides: object) -> AppConfig:
    """Build a valid production AppConfig for testing production guardrails."""
    defaults: dict[str, object] = {
        "APP_ENV": "production",
        "LOG_LEVEL": "INFO",
        "DATABASE_URL": SecretStr(TEST_DATABASE_URL),
        "MIGRATION_DATABASE_URL": SecretStr(TEST_MIGRATION_URL),
        "GOOGLE_CLIENT_ID": "1234567890-abcdef.apps.googleusercontent.com",
        "JWT_SECRET": SecretStr("9f2c8d1e4a7b6c0f3e5d2a8b1c4e7f90a2b3c4d5e6f7a8b9"),
        "COOKIE_SECURE": True,
        "CORS_ORIGINS": ["https://sports.ahduni.edu.in"],
        "SMTP_SECURITY": "starttls",
    }
    defaults.update(overrides)
    return AppConfig(_env_file=None, **defaults)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _clear_config_cache() -> Iterator[None]:
    """Ensure lru_cached AppConfig never leaks across tests."""
    get_config.cache_clear()
    yield
    get_config.cache_clear()


@pytest.fixture
def test_config() -> AppConfig:
    """Return a valid AppConfig configured for unit tests."""
    return make_test_config()


# --- Database test support -----------------------------------------------------------------


def db_test_url() -> str:
    """Return the URL of the PostgreSQL database that `db` tests may wipe."""
    return os.environ.get("TEST_DATABASE_URL", "").strip() or DEFAULT_DB_TEST_URL


def make_alembic_config(url: str) -> Config:
    """Alembic config for programmatic runs against ``url`` (same as ``alembic -x url=...``).

    Run commands with ``await asyncio.to_thread(command.upgrade, cfg, "head")``: env.py calls
    ``asyncio.run()``, which cannot run inside the test event loop.
    """
    cfg = Config(str(BACKEND_DIR / "alembic.ini"), cmd_opts=Namespace(x=[f"url={url}"]))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["configure_logger"] = False
    return cfg


def _require_test_database_name(url: str) -> None:
    """Refuse to touch any database whose name does not end in ``_test``."""
    database = make_url(url).database or ""
    if not database.endswith("_test"):
        pytest.fail(
            f"Refusing to run db tests against database {database!r}: TEST_DATABASE_URL must "
            "name a database ending in '_test' (the tests drop and recreate its public schema).",
            pytrace=False,
        )


@functools.cache
def _database_unavailable_reason(url: str) -> str | None:
    """Try one connection; return why it failed, or ``None`` when PostgreSQL answers."""

    async def probe() -> None:
        engine = create_async_engine(url, poolclass=NullPool, connect_args={"timeout": 5})
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        finally:
            await engine.dispose()

    try:
        # A separate thread keeps asyncio.run() away from pytest-asyncio's event loop.
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(lambda: asyncio.run(probe())).result()
    except Exception as exc:
        first_line = (str(exc).splitlines() or [""])[0]
        return f"{type(exc).__name__}: {first_line}"
    return None


def require_test_database() -> str:
    """Return the test DB URL; skip (locally) or fail (CI=true) when it is unusable."""
    url = db_test_url()
    _require_test_database_name(url)
    reason = _database_unavailable_reason(url)
    if reason is not None:
        message = (
            f"PostgreSQL test database is unreachable ({reason}). Start PostgreSQL 16 and set "
            "TEST_DATABASE_URL to run the `db` tests."
        )
        if os.environ.get("CI", "").strip().lower() == "true":
            pytest.fail(message, pytrace=False)
        pytest.skip(message)
    return url


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Apply the skip-locally / fail-in-CI rule to every test marked ``db``."""
    if item.get_closest_marker("db") is not None:
        require_test_database()


@pytest.fixture(scope="session")
async def migrated_engine() -> AsyncIterator[AsyncEngine]:
    """Engine on a freshly migrated test database (empty public schema + ``alembic upgrade head``).

    Tests run against the real migrations, never ``metadata.create_all()``.
    """
    url = require_test_database()
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        # Recreating schema public also drops every grant and default privilege on it (for
        # example the ones #11's init script gives the app role on au_sports_test), so the
        # test database URL must connect as the database owner or a superuser.
        async with engine.begin() as conn:
            await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            await conn.execute(text("CREATE SCHEMA public"))
        await asyncio.to_thread(command.upgrade, make_alembic_config(url), "head")
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def db_session(migrated_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Session whose work is rolled back after the test.

    One connection holds an outer transaction; the session runs inside SAVEPOINTs, so code under
    test may call ``commit()`` and ``rollback()`` freely and nothing outlives the test. After an
    expected IntegrityError, call ``await db_session.rollback()`` before using the session again.
    """
    async with migrated_engine.connect() as conn:
        outer = await conn.begin()
        session = AsyncSession(
            bind=conn,
            join_transaction_mode="create_savepoint",
            expire_on_commit=False,
        )
        try:
            yield session
        finally:
            await session.close()
            await outer.rollback()
