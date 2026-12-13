"""Real-transaction tests for ``PATCH /api/v1/admin/settings`` (#69): the singleton row lock.

The service locks ``system_settings`` (``SELECT ... FOR UPDATE``) before it reads, merges and
validates, so two saves never both start from the same old values: no lost update, and each audit
row's ``before`` is what the other save left.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.auth.session import CSRF_COOKIE, SESSION_COOKIE, create_session_token, new_csrf_token
from app.core.config import AppConfig
from app.db.session import get_session
from app.main import create_app
from app.models import AuditLog, User
from app.models.enums import Role
from app.repositories.system_settings import get_system_settings, get_system_settings_for_update
from tests.conftest import TEST_BASE_URL, TEST_COOKIE_DOMAIN, CommittedDb, run_concurrently
from tests.factories import make_settings, make_staff

pytestmark = [pytest.mark.db, pytest.mark.slow]

SETTINGS = "/api/v1/admin/settings"
# Long enough for a request that is not blocked to finish; it must still be waiting after it.
STILL_WAITING_SECONDS = 0.5


def _client_for(user: User, app: FastAPI) -> httpx.AsyncClient:
    config: AppConfig = app.state.config
    token, jti = create_session_token(user.id, config)
    csrf = new_csrf_token(jti, config)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=TEST_BASE_URL,
        headers={"Origin": config.CORS_ORIGINS[0], "X-CSRF-Token": csrf},
    )
    client.cookies.set(SESSION_COOKIE, token, domain=TEST_COOKIE_DOMAIN)
    client.cookies.set(CSRF_COOKIE, csrf, domain=TEST_COOKIE_DOMAIN)
    return client


def _app_on(committed_db: CommittedDb, test_config: AppConfig) -> FastAPI:
    app = create_app(test_config)

    async def _session() -> AsyncIterator[Any]:
        async with committed_db.session() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    return app


async def _setup(committed_db: CommittedDb, admins: int) -> list[User]:
    async with committed_db.session() as setup:
        await make_settings(setup)
        users = [await make_staff(setup, role=Role.SUPER_ADMIN) for _ in range(admins)]
        await setup.commit()
    return users


async def _audit_details(committed_db: CommittedDb) -> list[dict[str, Any]]:
    async with committed_db.session() as check:
        rows = await check.scalars(
            select(AuditLog).where(AuditLog.action_type == "SETTINGS_UPDATED")
        )
        return [dict(row.details) for row in rows]


async def test_a_save_waits_for_one_in_flight_and_starts_from_its_values(
    committed_db: CommittedDb, test_config: AppConfig
) -> None:
    (admin,) = await _setup(committed_db, admins=1)
    app = _app_on(committed_db, test_config)

    async with committed_db.session() as other, _client_for(admin, app) as client:
        # Another save holds the row and has changed the quota, not yet committed.
        row = await get_system_settings_for_update(other)
        row.default_daily_quota = 4
        await other.flush()

        request = asyncio.create_task(client.patch(SETTINGS, json={"default_daily_quota": 2}))
        done, _ = await asyncio.wait({request}, timeout=STILL_WAITING_SECONDS)
        assert not done, "the PATCH did not wait for the row lock"

        await other.commit()
        resp = await asyncio.wait_for(request, timeout=10)

    assert resp.status_code == 200, resp.text
    # Lowered from 4 (the committed value it read after the lock), not from 1.
    assert resp.json()["warnings"] == [
        "Bookings already made stay; the lower limit applies to new ones."
    ]
    (details,) = await _audit_details(committed_db)
    assert details["before"] == {"default_daily_quota": 4}
    assert details["after"] == {"default_daily_quota": 2}
    async with committed_db.session() as check:
        assert (await get_system_settings(check)).default_daily_quota == 2


async def test_parallel_saves_of_one_setting_are_applied_one_after_the_other(
    committed_db: CommittedDb, test_config: AppConfig
) -> None:
    first, second = await _setup(committed_db, admins=2)
    app = _app_on(committed_db, test_config)
    barrier = asyncio.Barrier(2)

    async def save(admin: User, quota: int) -> httpx.Response:
        async with _client_for(admin, app) as client:
            await barrier.wait()
            return await client.patch(SETTINGS, json={"default_daily_quota": quota})

    outcomes = await run_concurrently(save(first, 2), save(second, 3))

    assert all(isinstance(o, httpx.Response) and o.status_code == 200 for o in outcomes), outcomes
    details = await _audit_details(committed_db)
    changes = sorted(
        (d["before"]["default_daily_quota"], d["after"]["default_daily_quota"]) for d in details
    )
    # One started from the default, the other from what the first saved.
    assert changes in ([(1, 2), (2, 3)], [(1, 3), (3, 2)])
    final = next(after for before, after in changes if before != 1)
    async with committed_db.session() as check:
        assert (await get_system_settings(check)).default_daily_quota == final


async def test_a_save_that_the_committed_values_make_invalid_is_refused_whole(
    committed_db: CommittedDb, test_config: AppConfig
) -> None:
    """A stale page: the cutoff fits the slot length it saw, not the one saved meanwhile."""
    (admin,) = await _setup(committed_db, admins=1)
    app = _app_on(committed_db, test_config)

    async with committed_db.session() as other, _client_for(admin, app) as client:
        row = await get_system_settings_for_update(other)
        row.slot_duration_mins = 30
        await other.flush()

        request = asyncio.create_task(
            client.patch(SETTINGS, json={"walk_in_cutoff_mins": 45, "expiry_reminder_days": 14})
        )
        done, _ = await asyncio.wait({request}, timeout=STILL_WAITING_SECONDS)
        assert not done, "the PATCH did not wait for the row lock"

        await other.commit()
        resp = await asyncio.wait_for(request, timeout=10)

    assert resp.status_code == 400, resp.text
    assert resp.json()["details"]["field_errors"] == {
        "walk_in_cutoff_mins": (
            "The late booking cutoff must be shorter than a booking (30 minutes)."
        )
    }
    assert await _audit_details(committed_db) == []
    async with committed_db.session() as check:
        stored = await get_system_settings(check)
        assert (stored.slot_duration_mins, stored.walk_in_cutoff_mins) == (30, 15)
        assert stored.expiry_reminder_days == 30


async def test_parallel_saves_of_different_settings_keep_both(
    committed_db: CommittedDb, test_config: AppConfig
) -> None:
    first, second = await _setup(committed_db, admins=2)
    app = _app_on(committed_db, test_config)
    barrier = asyncio.Barrier(2)

    async def save(admin: User, body: dict[str, Any]) -> httpx.Response:
        async with _client_for(admin, app) as client:
            await barrier.wait()
            return await client.patch(SETTINGS, json=body)

    outcomes = await run_concurrently(
        save(first, {"default_daily_quota": 2}), save(second, {"advance_booking_days": 3})
    )

    assert all(isinstance(o, httpx.Response) and o.status_code == 200 for o in outcomes), outcomes
    async with committed_db.session() as check:
        stored = await get_system_settings(check)
        assert (stored.default_daily_quota, stored.advance_booking_days) == (2, 3)
        assert stored.updated_by in {first.id, second.id}
    details = await _audit_details(committed_db)
    assert sorted(((d["before"], d["after"]) for d in details), key=str) == sorted(
        [
            ({"default_daily_quota": 1}, {"default_daily_quota": 2}),
            ({"advance_booking_days": 0}, {"advance_booking_days": 3}),
        ],
        key=str,
    )
