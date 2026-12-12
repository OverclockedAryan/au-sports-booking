"""Shared pytest fixtures for backend unit and integration tests.

Database tests: mark them ``@pytest.mark.db`` (or ``pytestmark = pytest.mark.db``) and use
``db_session``. They run against ``TEST_DATABASE_URL`` (default below), migrated with the real
Alembic migrations once per session. Locally they are skipped when PostgreSQL is unreachable; in
CI (``CI=true``) they fail instead.

Rows come from the factories in ``tests/factories.py`` (``make_student``, ``make_venue``,
``make_booking``, ...). Calling the API: ``client`` is anonymous; ``client_as(user)`` is signed in::

    async def test_something(db_session: AsyncSession, client_as: ClientAs) -> None:
        admin = await make_staff(db_session, role=Role.SUPER_ADMIN)
        resp = await client_as(admin).get("/api/v1/me")

Time: ``frozen_time("2026-12-11T17:05:00+05:30")`` freezes the Python clock (not PostgreSQL's).
Concurrency: ``committed_db`` (tests marked ``slow``) gives sessions on separate connections that
really commit; run them together with ``run_concurrently(...)``.
"""

import asyncio
import functools
import os
from argparse import Namespace
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self

import httpx
import pytest
import time_machine
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.auth.session import CSRF_COOKIE, SESSION_COOKIE, create_session_token, new_csrf_token
from app.core.config import AppConfig, get_config
from app.db.session import get_session
from app.main import create_app
from app.models.enums import STAFF_ROLES, Role, VerificationStatus
from app.models.user import User
from tests.factories import make_staff, make_student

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


def _require_test_database_name(url: str | URL) -> None:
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


# --- Acting as a user ------------------------------------------------------------------------

TEST_BASE_URL = "http://testserver"
# http.cookiejar keys host-only cookies for a dotless host as "<host>.local". Using the same key
# lets the app's Set-Cookie headers replace or clear the helper's cookies, as in a browser.
TEST_COOKIE_DOMAIN = "testserver.local"


def parse_set_cookies(headers: Iterable[str]) -> dict[str, tuple[str, set[str]]]:
    """Map cookie name -> (value, attributes) for raw ``Set-Cookie`` header values.

    Attributes are lowercased (names and the ``SameSite`` value are case-insensitive), e.g.
    ``{"httponly", "max-age=0", "path=/", "samesite=lax"}``. A repeated cookie name fails.
    """
    cookies: dict[str, tuple[str, set[str]]] = {}
    for raw in headers:
        first, *attributes = [part.strip() for part in raw.split(";")]
        name, _, value = first.partition("=")
        assert name not in cookies, f"duplicate Set-Cookie for {name}"
        cookies[name] = (value, {attribute.lower() for attribute in attributes})
    return cookies


class MakeUser(Protocol):
    """Signature of the ``make_user`` fixture."""

    async def __call__(
        self,
        *,
        role: Role = ...,
        verification_status: VerificationStatus | None = ...,
        **fields: Any,
    ) -> User: ...


ClientAs = Callable[[User], httpx.AsyncClient]
"""Signature of the ``client_as`` fixture."""


@pytest.fixture
def make_user(db_session: AsyncSession) -> MakeUser:
    """Insert a ``users`` row (flushed, rolled back after the test) and return it.

    A thin wrapper over ``tests.factories``: staff come from ``make_staff`` (``APPROVED``, signed
    in); students from ``make_student`` without ID photos or onboarding, ``PENDING`` by default.
    An ``APPROVED`` student gets ``verified_until`` 180 days ahead. Any other column can be passed
    as a keyword (``program_id=...``, ``full_name=None``, ...); an explicit ``None`` stores
    ``NULL`` (``verified_until=None``).
    """

    async def _make_user(
        *,
        role: Role = Role.STUDENT,
        verification_status: VerificationStatus | None = None,
        **fields: Any,
    ) -> User:
        if role in STAFF_ROLES:
            if verification_status is not None:
                fields["verification_status"] = verification_status
            return await make_staff(db_session, role=role, **fields)
        return await make_student(
            db_session,
            status=verification_status or VerificationStatus.PENDING,
            with_id_card=False,
            **fields,
        )

    return _make_user


@pytest.fixture
def test_app(test_config: AppConfig, db_session: AsyncSession) -> FastAPI:
    """App under test whose ``get_session`` dependency yields the test ``db_session``.

    Tests may add their own routes to it before making requests.
    """
    app = create_app(test_config)

    async def _test_session() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_session] = _test_session
    return app


@pytest.fixture
async def client_as(test_app: FastAPI, test_config: AppConfig) -> AsyncIterator[ClientAs]:
    """Return a factory: ``client_as(user)`` is an ``httpx.AsyncClient`` signed in as ``user``.

    The client sends a valid ``au_session`` cookie, the matching ``csrf_token`` cookie, the same
    token in ``X-CSRF-Token`` and an ``Origin`` from ``CORS_ORIGINS``. Clients close after the
    test.
    """
    clients: list[httpx.AsyncClient] = []

    def _client_as(user: User) -> httpx.AsyncClient:
        token, jti = create_session_token(user.id, test_config)
        csrf_token = new_csrf_token(jti, test_config)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=test_app),
            base_url=TEST_BASE_URL,
            headers={"X-CSRF-Token": csrf_token, "Origin": test_config.CORS_ORIGINS[0]},
        )
        client.cookies.set(SESSION_COOKIE, token, domain=TEST_COOKIE_DOMAIN)
        client.cookies.set(CSRF_COOKIE, csrf_token, domain=TEST_COOKIE_DOMAIN)
        clients.append(client)
        return client

    try:
        yield _client_as
    finally:
        for client in clients:
            await client.aclose()


@pytest.fixture
async def client(test_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Anonymous ``httpx.AsyncClient`` for ``test_app``, whose ``get_session`` is ``db_session``.

    No cookies and no CSRF header; use ``client_as(user)`` to call the API signed in.
    """
    transport = httpx.ASGITransport(app=test_app)
    async with httpx.AsyncClient(transport=transport, base_url=TEST_BASE_URL) as anonymous:
        yield anonymous


# --- Frozen time -----------------------------------------------------------------------------


class FrozenClock:
    """A running ``time_machine`` travel; as a context manager it stops on exit.

    Freezes Python's clock (``now_ist()``, ``today_ist()``, ``now_utc()`` and the ``created_at``
    model defaults), not PostgreSQL's: ``now()`` / ``CURRENT_TIMESTAMP`` in SQL, and server
    defaults on raw ``INSERT``s, still return the real time. That is why code sets timestamps from
    Python (coding-standards.md "Backend layering"). ``time.monotonic()`` is not frozen either, so
    asyncio and asyncpg timeouts keep working.
    """

    def __init__(self, destination: datetime | str, *, tick: bool) -> None:
        self._travel = time_machine.travel(_aware(destination), tick=tick)
        self._traveller: time_machine.Traveller | None = self._travel.start()

    def _running(self) -> time_machine.Traveller:
        if self._traveller is None:
            raise RuntimeError("This frozen clock has already been stopped.")
        return self._traveller

    def shift(self, delta: timedelta) -> None:
        """Move the frozen clock by ``delta`` (negative goes back)."""
        self._running().shift(delta)

    def move_to(self, destination: datetime | str) -> None:
        """Jump the frozen clock to another timezone-aware instant."""
        self._running().move_to(_aware(destination))

    def stop(self) -> None:
        """Return to real time; a second call does nothing."""
        if self._traveller is not None:
            self._traveller = None
            self._travel.stop()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.stop()


def _aware(destination: datetime | str) -> datetime:
    """Parse ``destination``; refuse a naive time, whose meaning would depend on the machine."""
    instant = datetime.fromisoformat(destination) if isinstance(destination, str) else destination
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError(
            "frozen_time needs a timezone-aware time, e.g. '2026-12-11T17:05:00+05:30'."
        )
    return instant


class FreezeTime(Protocol):
    """Signature of the ``frozen_time`` fixture."""

    def __call__(self, destination: datetime | str, *, tick: bool = ...) -> FrozenClock: ...


@pytest.fixture
def frozen_time() -> Iterator[FreezeTime]:
    """Return ``frozen_time(destination, tick=False)``, which freezes Python's clock at once.

    Frozen until the end of the test, or of a ``with`` block::

        clock = frozen_time("2026-12-11T17:05:00+05:30")
        clock.shift(timedelta(minutes=10))  # 5:15 PM

        with frozen_time("2026-12-11T17:05:00+05:30"):
            booking = await make_booking(...)  # created_at == 5:05 PM IST

    ``tick=True`` lets time run on from the destination. The database clock is NOT frozen: SQL
    ``now()`` still returns the real time (see ``FrozenClock``). Nested clocks must stop in
    reverse order, which ``with`` blocks and the end of the test do.
    """
    clocks: list[FrozenClock] = []

    def _freeze(destination: datetime | str, *, tick: bool = False) -> FrozenClock:
        clock = FrozenClock(destination, tick=tick)
        clocks.append(clock)
        return clock

    try:
        yield _freeze
    finally:
        for clock in reversed(clocks):
            clock.stop()


# --- Real transactions for concurrency tests ------------------------------------------------

# Never wait forever for a lock while cleaning up (e.g. behind a session a test left open).
TRUNCATE_LOCK_TIMEOUT = "10s"


async def truncate_all_tables(engine: AsyncEngine) -> None:
    """Empty every table in ``public`` except ``alembic_version`` (``RESTART IDENTITY CASCADE``).

    Runs as the test database URL's role, which owns the schema (``migrated_engine`` recreates
    it). ``TRUNCATE`` fires no row triggers, so the append-only ``audit_logs`` trigger, which
    rejects ``DELETE``, does not stop it; the app role has no ``TRUNCATE`` privilege (#11).
    """
    _require_test_database_name(engine.url)
    async with engine.begin() as conn:
        await conn.execute(text(f"SET LOCAL lock_timeout = '{TRUNCATE_LOCK_TIMEOUT}'"))
        tables = (
            await conn.execute(
                text(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                    "AND tablename <> 'alembic_version' ORDER BY tablename"
                )
            )
        ).scalars()
        quote = conn.dialect.identifier_preparer.quote
        names = ", ".join(f"public.{quote(table)}" for table in tables)
        if names:
            # Table names come from the catalog, not from input.
            await conn.execute(text(f"TRUNCATE TABLE {names} RESTART IDENTITY CASCADE"))


class CommittedDb:
    """Sessions for concurrency tests, each on its own connection, whose commits are real.

    ``migrated_engine`` has no connection pool, so every session opens a separate PostgreSQL
    connection and transactions really run side by side. Nothing is rolled back for you:
    ``committed_db`` empties every table after the test.
    """

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self._factory = async_sessionmaker(engine, expire_on_commit=False)
        self._sessions: list[AsyncSession] = []

    def session(self) -> AsyncSession:
        """A new session (use ``async with``); any left open is closed after the test."""
        session = self._factory()
        self._sessions.append(session)
        return session

    async def close(self) -> None:
        """Close every session handed out, rolling back whatever is still uncommitted."""
        for session in self._sessions:
            await session.close()
        self._sessions.clear()


@pytest.fixture
async def committed_db(
    migrated_engine: AsyncEngine, request: pytest.FixtureRequest
) -> AsyncIterator[CommittedDb]:
    """Committed rows and real parallel transactions for concurrency tests (``asyncio.gather``).

    Mark such tests ``@pytest.mark.db`` and ``@pytest.mark.slow``, and don't combine the fixture
    with ``db_session``: its open transaction would block the cleanup. Every table except
    ``alembic_version`` is truncated before and after the test, and only in a ``*_test``
    database::

        async with committed_db.session() as session:
            court = await make_venue(session, capacity=1)
            await session.commit()
        results = await run_concurrently(*(book(court.id) for _ in range(10)))
    """
    if request.node.get_closest_marker("slow") is None:
        pytest.fail("Tests using committed_db must be marked @pytest.mark.slow.", pytrace=False)
    if "db_session" in request.fixturenames:
        pytest.fail("committed_db cannot be combined with db_session.", pytrace=False)
    _require_test_database_name(migrated_engine.url)
    db = CommittedDb(migrated_engine)
    await truncate_all_tables(migrated_engine)
    try:
        yield db
    finally:
        await db.close()
        await truncate_all_tables(migrated_engine)


# Long enough for any real race; short enough that a deadlock fails the test instead of CI.
CONCURRENCY_TIMEOUT_SECONDS = 30.0


async def run_concurrently[ResultT](
    *coros: Awaitable[ResultT], time_limit: float = CONCURRENCY_TIMEOUT_SECONDS
) -> list[ResultT | BaseException]:
    """Run ``coros`` at the same time (``asyncio.gather``) and return their outcomes in order.

    Each outcome is the coroutine's result or the exception it raised, so a test can count
    winners and losers. Raises ``TimeoutError`` if they are not all done within ``time_limit``
    seconds. To be sure every transaction is open before any of them writes, have each
    coroutine wait on a shared ``asyncio.Barrier(len(coros))`` after its first statement.
    """
    async with asyncio.timeout(time_limit):
        return await asyncio.gather(*coros, return_exceptions=True)
