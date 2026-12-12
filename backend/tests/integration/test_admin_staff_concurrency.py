"""Real-transaction concurrency tests for ``/api/v1/admin/staff`` (#68)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.session import CSRF_COOKIE, SESSION_COOKIE, create_session_token, new_csrf_token
from app.core.config import AppConfig
from app.db.session import get_session
from app.main import create_app
from app.models import AuditLog, User
from app.models.enums import AuditAction, AuditTarget, Role
from app.repositories import users as users_repo
from app.services import staff as staff_service
from app.services.audit import record_audit
from tests.conftest import (
    TEST_BASE_URL,
    TEST_COOKIE_DOMAIN,
    CommittedDb,
    run_concurrently,
)
from tests.factories import make_settings, make_staff

pytestmark = pytest.mark.db

STAFF_PATH = "/api/v1/admin/staff"


def _staff_url(user: User) -> str:
    return f"{STAFF_PATH}/{user.id}"


def _http_client_for(user: User, app: FastAPI) -> httpx.AsyncClient:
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


def _app_on_committed_db(committed_db: CommittedDb, test_config: AppConfig) -> FastAPI:
    app = create_app(test_config)

    async def _session() -> AsyncIterator[Any]:
        async with committed_db.session() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    return app


def _unwrap_responses(outcomes: list[httpx.Response | BaseException]) -> list[httpx.Response]:
    responses: list[httpx.Response] = []
    for outcome in outcomes:
        assert isinstance(outcome, httpx.Response), f"Unexpected error: {outcome!r}"
        responses.append(outcome)
    return responses


@pytest.mark.slow
async def test_parallel_self_demotions_leave_one_super_admin(
    committed_db: CommittedDb, test_config: AppConfig
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        sa1 = await make_staff(setup, role=Role.SUPER_ADMIN)
        sa2 = await make_staff(setup, role=Role.SUPER_ADMIN)
        await setup.commit()

    app = _app_on_committed_db(committed_db, test_config)
    barrier = asyncio.Barrier(2)

    async def demote(caller: User) -> httpx.Response:
        async with _http_client_for(caller, app) as client:
            await barrier.wait()
            return await client.patch(_staff_url(caller), json={"role": "view_only"})

    resps = _unwrap_responses(await run_concurrently(demote(sa1), demote(sa2)))
    statuses = sorted(r.status_code for r in resps)
    assert statuses == [200, 409]
    loser = next(r for r in resps if r.status_code == 409)
    assert loser.json()["error_code"] == "LAST_SUPER_ADMIN"

    async with committed_db.session() as check:
        remaining = await check.scalar(
            select(func.count()).select_from(User).where(User.role == Role.SUPER_ADMIN)
        )
    assert remaining == 1


@pytest.mark.slow
async def test_parallel_mutual_demotions_leave_one_super_admin(
    committed_db: CommittedDb, test_config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        sa1 = await make_staff(setup, role=Role.SUPER_ADMIN)
        sa2 = await make_staff(setup, role=Role.SUPER_ADMIN)
        await setup.commit()

    app = _app_on_committed_db(committed_db, test_config)
    barrier = asyncio.Barrier(2)

    # Synchronize after authorization, not before the request: an already
    # demoted caller making a fresh request should receive 403 instead.
    lock = users_repo.lock_super_admins_for_no_key_update

    async def synchronized_lock(session: AsyncSession) -> list[User]:
        await asyncio.wait_for(barrier.wait(), timeout=5)
        return await lock(session)

    monkeypatch.setattr(users_repo, "lock_super_admins_for_no_key_update", synchronized_lock)

    async def demote(caller: User, target: User) -> httpx.Response:
        async with _http_client_for(caller, app) as client:
            return await client.patch(_staff_url(target), json={"role": "view_only"})

    resps = _unwrap_responses(await run_concurrently(demote(sa1, sa2), demote(sa2, sa1)))
    statuses = sorted(r.status_code for r in resps)
    assert statuses == [200, 409]
    loser = next(r for r in resps if r.status_code == 409)
    assert loser.json()["error_code"] == "LAST_SUPER_ADMIN"
    demoted = sa1 if resps[0] is loser else sa2
    async with _http_client_for(demoted, app) as client:
        denied = await client.get(STAFF_PATH)
        assert denied.status_code == 403
        assert denied.json()["error_code"] == "FORBIDDEN_ROLE"

    async with committed_db.session() as check:
        remaining = await check.scalar(
            select(func.count()).select_from(User).where(User.role == Role.SUPER_ADMIN)
        )
        assert await check.scalar(select(func.count()).select_from(AuditLog)) == 1
    assert remaining == 1


@pytest.mark.slow
async def test_parallel_add_same_staff_email_returns_one_201_and_one_409(
    committed_db: CommittedDb, test_config: AppConfig
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        sa1 = await make_staff(setup, role=Role.SUPER_ADMIN)
        sa2 = await make_staff(setup, role=Role.SUPER_ADMIN)
        await setup.commit()

    app = _app_on_committed_db(committed_db, test_config)
    barrier = asyncio.Barrier(2)
    target_email = f"parallel.{uuid.uuid4().hex[:8]}@ahduni.edu.in"

    async def add(caller: User) -> httpx.Response:
        async with _http_client_for(caller, app) as client:
            await barrier.wait()
            return await client.post(STAFF_PATH, json={"email": target_email})

    resps = _unwrap_responses(await run_concurrently(add(sa1), add(sa2)))
    statuses = sorted(r.status_code for r in resps)
    assert statuses == [201, 409]
    loser = next(r for r in resps if r.status_code == 409)
    assert loser.json()["error_code"] == "ALREADY_STAFF"

    async with committed_db.session() as check:
        count = await check.scalar(
            select(func.count()).select_from(User).where(User.email == target_email)
        )
    assert count == 1


# --- Further races (audit) ----------------------------------------------------------------------


async def _super_admins(committed_db: CommittedDb) -> list[User]:
    async with committed_db.session() as check:
        stmt = select(User).where(User.role == Role.SUPER_ADMIN)
        return list((await check.scalars(stmt)).all())


async def _audit_actions(committed_db: CommittedDb) -> list[str]:
    async with committed_db.session() as check:
        return sorted((await check.scalars(select(AuditLog.action_type))).all())


@pytest.mark.slow
async def test_parallel_mutual_removals_leave_one_super_admin(
    committed_db: CommittedDb, test_config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        sa1 = await make_staff(setup, role=Role.SUPER_ADMIN)
        sa2 = await make_staff(setup, role=Role.SUPER_ADMIN)
        await setup.commit()

    app = _app_on_committed_db(committed_db, test_config)
    barrier = asyncio.Barrier(2)
    lock = users_repo.lock_super_admins_for_no_key_update

    async def synchronized_lock(session: AsyncSession) -> list[User]:
        await asyncio.wait_for(barrier.wait(), timeout=5)
        return await lock(session)

    monkeypatch.setattr(users_repo, "lock_super_admins_for_no_key_update", synchronized_lock)

    async def remove(caller: User, target: User) -> httpx.Response:
        async with _http_client_for(caller, app) as client:
            return await client.delete(_staff_url(target))

    resps = _unwrap_responses(await run_concurrently(remove(sa1, sa2), remove(sa2, sa1)))

    assert sorted(r.status_code for r in resps) == [204, 403]
    loser = next(r for r in resps if r.status_code == 403)
    assert loser.json()["error_code"] == "FORBIDDEN"  # the loser is a student by now
    assert len(await _super_admins(committed_db)) == 1
    assert await _audit_actions(committed_db) == ["STAFF_REMOVED"]


@pytest.mark.slow
async def test_three_super_admins_stepping_down_at_once_leave_exactly_one(
    committed_db: CommittedDb, test_config: AppConfig
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        admins = [await make_staff(setup, role=Role.SUPER_ADMIN) for _ in range(3)]
        await setup.commit()

    app = _app_on_committed_db(committed_db, test_config)
    barrier = asyncio.Barrier(3)

    async def step_down(caller: User, how: str) -> httpx.Response:
        async with _http_client_for(caller, app) as client:
            await barrier.wait()
            if how == "delete":
                return await client.delete(_staff_url(caller))
            return await client.patch(_staff_url(caller), json={"role": how})

    resps = _unwrap_responses(
        await run_concurrently(
            step_down(admins[0], "view_only"),
            step_down(admins[1], "delete"),
            step_down(admins[2], "reception_admin"),
        )
    )

    refused = [r for r in resps if r.status_code == 409]
    assert len(refused) == 1, [r.text for r in resps]
    assert refused[0].json()["error_code"] == "LAST_SUPER_ADMIN"
    assert all(r.status_code in (200, 204) for r in resps if r not in refused)
    (survivor,) = await _super_admins(committed_db)
    assert survivor.last_sign_in_at is not None
    assert len(await _audit_actions(committed_db)) == 2


@pytest.mark.slow
async def test_a_role_change_racing_a_removal_of_the_same_person_ends_as_a_student(
    committed_db: CommittedDb, test_config: AppConfig
) -> None:
    async with committed_db.session() as setup:
        await make_settings(setup)
        sa1 = await make_staff(setup, role=Role.SUPER_ADMIN)
        sa2 = await make_staff(setup, role=Role.SUPER_ADMIN)
        target = await make_staff(setup, role=Role.SUPER_ADMIN)
        await setup.commit()

    app = _app_on_committed_db(committed_db, test_config)
    barrier = asyncio.Barrier(2)

    async def demote() -> httpx.Response:
        async with _http_client_for(sa1, app) as client:
            await barrier.wait()
            return await client.patch(_staff_url(target), json={"role": "view_only"})

    async def remove() -> httpx.Response:
        async with _http_client_for(sa2, app) as client:
            await barrier.wait()
            return await client.delete(_staff_url(target))

    patch, delete = _unwrap_responses(await run_concurrently(demote(), remove()))

    assert delete.status_code == 204
    assert patch.status_code in (200, 404), patch.text
    async with committed_db.session() as check:
        row = await check.get(User, target.id)
        assert row is not None and row.role == Role.STUDENT
    expected = ["STAFF_REMOVED"] + (["STAFF_ROLE_CHANGED"] if patch.status_code == 200 else [])
    assert await _audit_actions(committed_db) == sorted(expected)


@pytest.mark.slow
@pytest.mark.parametrize("change", ["demote_the_busy_admin", "demote_someone_else", "remove"])
async def test_staff_changes_never_wait_on_another_super_admins_audited_action(
    committed_db: CommittedDb, change: str
) -> None:
    """An open transaction that wrote an audit row as Super admin B holds FOR KEY SHARE on B's
    row (the actor_id foreign key). The Super-admin lock is FOR NO KEY UPDATE, never FOR UPDATE,
    so a staff change, including one to B's own role, goes through without waiting."""
    async with committed_db.session() as setup:
        await make_settings(setup)
        actor = await make_staff(setup, role=Role.SUPER_ADMIN)
        busy = await make_staff(setup, role=Role.SUPER_ADMIN)
        other = await make_staff(setup, role=Role.VIEW_ONLY)
        await setup.commit()

    async with committed_db.session() as busy_tx:
        busy_row = await busy_tx.get(User, busy.id)
        assert busy_row is not None
        await record_audit(
            busy_tx,
            actor=busy_row,
            action=AuditAction.SETTINGS_UPDATED,
            target_type=AuditTarget.SYSTEM_SETTINGS,
            target_id=1,
        )  # flushed, not committed: B's row is now held FOR KEY SHARE

        async with committed_db.session() as session, asyncio.timeout(5):
            caller = await session.get(User, actor.id)
            assert caller is not None
            if change == "remove":
                await staff_service.remove_staff(
                    session, actor=caller, user_id=other.id, super_admin_emails=()
                )
            else:
                target = busy.id if change == "demote_the_busy_admin" else other.id
                await staff_service.change_staff_role(
                    session, actor=caller, user_id=target, role=Role.RECEPTION_ADMIN
                )
        await busy_tx.rollback()
