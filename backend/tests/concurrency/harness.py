"""Shared harness for the concurrency suite (#59).

Every simulated request gets its own database session, hence its own PostgreSQL connection and
transaction: ``migrated_engine`` has no connection pool, and ``Race`` overrides ``get_session``
so each request opens a fresh session on it. Never share one ``AsyncSession`` between racing
requests: one session is one connection, and its statements would queue up instead of racing.

``Race.fire`` sends the requests through the real ASGI app with ``asyncio.gather``. Each request
first opens its transaction (``SELECT 1``) and then waits on an ``asyncio.Barrier``, so every
transaction is open before any of them takes a lock. Each request is signed in as its own
seeded student with a valid session cookie and CSRF pair. The clock is frozen inside opening
hours (``NOW``); the database clock is not, and nothing here depends on it.

Where a test needs one transaction to be waiting on another, it holds a lock in a separate
session and polls ``pg_stat_activity`` (``wait_until_lock_waiters``) until PostgreSQL itself
reports the waiter; there are no sleeps used as synchronisation.
"""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Sequence
from datetime import datetime, timedelta

import httpx
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.auth.session import CSRF_COOKIE, SESSION_COOKIE, create_session_token, new_csrf_token
from app.core.config import AppConfig
from app.core.time import IST
from app.db.session import get_session
from app.main import create_app
from app.models.user import User
from tests.conftest import (
    TEST_BASE_URL,
    TEST_COOKIE_DOMAIN,
    make_test_config,
    run_concurrently,
)

NOW = "2026-12-14T07:00:00+05:30"
URL = "/api/v1/bookings"
LOCK_WAIT_TIMEOUT_SECONDS = 10.0

Attempt = tuple[User, int, datetime]
"""A request to make: the student, the court id and the slot start."""


def at(hour: int, day: int = 14) -> datetime:
    """``hour``:00 IST on December ``day`` 2026 (the frozen day is the 14th)."""
    return datetime(2026, 12, day, hour, tzinfo=IST)


def outcome(response: httpx.Response) -> tuple[int, str | None]:
    """``(status, error_code)``; the code is ``None`` on success."""
    if response.is_success:
        return response.status_code, None
    body = response.json()
    return response.status_code, body.get("error_code")


def tally(responses: Sequence[httpx.Response]) -> Counter[tuple[int, str | None]]:
    """Count the responses by ``(status, error_code)``."""
    return Counter(outcome(response) for response in responses)


class Race:
    """The real app whose every request runs in its own session, plus helpers to race them."""

    def __init__(self, engine: AsyncEngine, config: AppConfig | None = None) -> None:
        self.engine = engine
        self.config = config or make_test_config()
        self.app: FastAPI = create_app(self.config)
        self._factory = async_sessionmaker(engine, expire_on_commit=False)
        self._barrier: asyncio.Barrier | None = None
        self.app.dependency_overrides[get_session] = self._request_session

    async def _request_session(self) -> AsyncIterator[AsyncSession]:
        async with self._factory() as session:
            await session.execute(text("SELECT 1"))  # the transaction is open
            if self._barrier is not None:
                await self._barrier.wait()  # ...and so is everyone else's
            try:
                yield session
            finally:
                if session.in_transaction():
                    await session.rollback()

    def client(self, user: User) -> httpx.AsyncClient:
        """A client signed in as ``user`` with a valid CSRF cookie, header and ``Origin``."""
        token, jti = create_session_token(user.id, self.config)
        csrf_token = new_csrf_token(jti, self.config)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url=TEST_BASE_URL,
            headers={"X-CSRF-Token": csrf_token, "Origin": self.config.CORS_ORIGINS[0]},
        )
        client.cookies.set(SESSION_COOKIE, token, domain=TEST_COOKIE_DOMAIN)
        client.cookies.set(CSRF_COOKIE, csrf_token, domain=TEST_COOKIE_DOMAIN)
        return client

    async def book(self, user: User, venue_id: int, start: datetime) -> httpx.Response:
        """One ``POST /bookings`` for the one-hour slot at ``start``, as ``user``."""
        async with self.client(user) as client:
            return await client.post(
                URL,
                json={
                    "venue_id": venue_id,
                    "start_time": start.isoformat(),
                    "end_time": (start + timedelta(hours=1)).isoformat(),
                },
            )

    async def fire(self, attempts: Sequence[Attempt]) -> list[httpx.Response]:
        """Run every attempt at once; each waits at a barrier with its transaction open."""
        self._barrier = asyncio.Barrier(len(attempts))
        try:
            results = await run_concurrently(*(self.book(*attempt) for attempt in attempts))
        finally:
            self._barrier = None
        responses: list[httpx.Response] = []
        for result in results:
            assert isinstance(result, httpx.Response), f"request raised {result!r}"
            responses.append(result)
        return responses

    def start_booking(self, attempt: Attempt) -> "asyncio.Task[httpx.Response]":
        """Start one booking in the background (no barrier); await the task for the response."""
        return asyncio.create_task(self.book(*attempt))


async def wait_until_lock_waiters(engine: AsyncEngine, count: int) -> None:
    """Return once PostgreSQL reports ``count`` sessions waiting on a lock.

    Polls ``pg_stat_activity``; bounded, so a booking that never blocks fails the test.
    """
    query = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with asyncio.timeout(LOCK_WAIT_TIMEOUT_SECONDS):
        while True:
            async with engine.connect() as conn:
                waiting: int = (await conn.execute(query)).scalar_one()
            if waiting >= count:
                return
            await asyncio.sleep(0.01)


async def assert_invariants(
    engine: AsyncEngine, *, now: datetime, check_capacity: bool = True
) -> None:
    """The booking invariants, checked in SQL on a fresh connection (booking-engine.md).

    ``check_capacity=False`` for tests that change a court's capacity on purpose.
    """
    checks = {
        "two CONFIRMED bookings share a spot": (
            "SELECT venue_id, start_time, spot_no FROM bookings WHERE status = 'CONFIRMED' "
            "GROUP BY venue_id, start_time, spot_no HAVING count(*) > 1"
        ),
        "a student holds two CONFIRMED spots in one slot": (
            "SELECT venue_id, start_time, user_id FROM bookings WHERE status = 'CONFIRMED' "
            "GROUP BY venue_id, start_time, user_id HAVING count(*) > 1"
        ),
        "a CONFIRMED booking overlaps a block": (
            "SELECT b.id FROM bookings b JOIN admin_blocks ab ON ab.venue_id = b.venue_id "
            "AND ab.start_time < b.end_time AND ab.end_time > b.start_time "
            "WHERE b.status = 'CONFIRMED'"
        ),
        "two blocks overlap on one court": (
            "SELECT a.id FROM admin_blocks a JOIN admin_blocks b ON a.venue_id = b.venue_id "
            "AND a.id < b.id AND a.start_time < b.end_time AND a.end_time > b.start_time"
        ),
        # Closing cancels every booking with end_time > now (booking-engine.md section 3), so an
        # in-progress booking counts as future too.
        "a future CONFIRMED booking on an inactive court or sport": (
            "SELECT b.id FROM bookings b JOIN venues v ON v.id = b.venue_id "
            "JOIN sports s ON s.id = v.sport_id WHERE b.status = 'CONFIRMED' "
            "AND b.end_time > :now AND (NOT v.is_active OR NOT s.is_active)"
        ),
    }
    if check_capacity:
        checks["a slot holds more CONFIRMED bookings than the court's capacity"] = (
            "SELECT b.venue_id, b.start_time FROM bookings b JOIN venues v ON v.id = b.venue_id "
            "WHERE b.status = 'CONFIRMED' GROUP BY b.venue_id, b.start_time, v.capacity "
            "HAVING count(*) > v.capacity"
        )
    async with engine.connect() as conn:
        for message, sql in checks.items():
            rows = (await conn.execute(text(sql), {"now": now})).all()
            assert not rows, f"{message}: {rows}"


async def confirmed_spots(engine: AsyncEngine, venue_id: int, start: datetime) -> list[int]:
    """The ``spot_no`` of every CONFIRMED booking of the slot, sorted."""
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT spot_no FROM bookings WHERE venue_id = :venue_id "
                "AND start_time = :start AND status = 'CONFIRMED' ORDER BY spot_no"
            ),
            {"venue_id": venue_id, "start": start},
        )
        return [row[0] for row in rows]
