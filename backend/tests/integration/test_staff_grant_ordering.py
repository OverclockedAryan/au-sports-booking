"""A staff grant cannot commit after its caller loses authority (#68)."""

import asyncio
import uuid

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.models import AuditLog, User
from app.models.enums import Role
from app.repositories import users
from tests.conftest import CommittedDb, run_concurrently
from tests.factories import make_settings, make_staff, make_student
from tests.integration.test_admin_staff_concurrency import (
    STAFF_PATH,
    _app_on_committed_db,
    _http_client_for,
    _staff_url,
)

pytestmark = [pytest.mark.db, pytest.mark.slow]
EMAIL = "ordering.test@ahduni.edu.in"


async def _revoke(client: httpx.AsyncClient, actor: User, remove: bool) -> None:
    if remove:
        assert (await client.delete(_staff_url(actor))).status_code == 204
    else:
        response = await client.patch(_staff_url(actor), json={"role": "view_only"})
        assert response.status_code == 200


@pytest.mark.parametrize("remove", [False, True])
@pytest.mark.parametrize("promote", [False, True])
@pytest.mark.parametrize("grant_first", [False, True])
async def test_grant_and_revocation_serialize(
    committed_db: CommittedDb,
    test_config: AppConfig,
    monkeypatch: pytest.MonkeyPatch,
    remove: bool,
    promote: bool,
    grant_first: bool,
) -> None:
    async with committed_db.session() as s:
        await make_settings(s)
        actor, other = await make_staff(s), await make_staff(s)
        if promote:
            await make_student(s, email=EMAIL)
        await s.commit()
    app = _app_on_committed_db(committed_db, test_config)
    lock = users.get_staff_by_id_for_no_key_update
    async with _http_client_for(actor, app) as caller, _http_client_for(other, app) as admin:
        reached = asyncio.Event()
        resume = asyncio.Event()
        pid = 0

        async def pause(session: AsyncSession, user_id: uuid.UUID) -> User | None:
            nonlocal pid
            # Only pause POST; the concurrent revocation uses the real repository.
            monkeypatch.setattr(users, "get_staff_by_id_for_no_key_update", lock)
            pid = int((await session.scalar(text("SELECT pg_backend_pid()"))) or 0)
            if grant_first:
                current = await lock(session, user_id)
                reached.set()
                await resume.wait()
                return current
            reached.set()
            await resume.wait()
            return await lock(session, user_id)

        monkeypatch.setattr(users, "get_staff_by_id_for_no_key_update", pause)
        async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
            grant = tasks.create_task(
                caller.post(STAFF_PATH, json={"email": EMAIL, "role": "super_admin"})
            )
            await reached.wait()
            if grant_first:
                revoke = tasks.create_task(_revoke(admin, actor, remove))
                # Observe the actual lock wait rather than relying on a sleep.
                async with committed_db.session() as observer:
                    query = text(
                        "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                        "WHERE datname = current_database() "
                        "AND :pid = ANY(pg_blocking_pids(pid)))"
                    )
                    while not await observer.scalar(query, {"pid": pid}):
                        assert not revoke.done(), "revocation passed the grant's actor lock"
                        await observer.execute(text("SELECT pg_stat_clear_snapshot()"))
                        await asyncio.sleep(0.01)
            else:
                await _revoke(admin, actor, remove)
            resume.set()
        assert (await caller.get(STAFF_PATH)).status_code == 403
    response = grant.result()
    if grant_first:
        assert response.status_code == 201
    else:
        assert response.status_code == 403
        assert response.json()["error_code"] == ("FORBIDDEN" if remove else "FORBIDDEN_ROLE")
    async with committed_db.session() as check:
        target = await users.get_user_by_email(check, EMAIL)
        if grant_first:
            assert target is not None and target.role == Role.SUPER_ADMIN
        elif promote:
            assert target is not None and target.role == Role.STUDENT
        else:
            assert target is None
        actions = list(await check.scalars(select(AuditLog.action_type)))
        assert len(actions) == (2 if grant_first else 1)
        assert ("STAFF_ADDED" in actions) == grant_first


async def test_cross_adds_do_not_deadlock(
    committed_db: CommittedDb, test_config: AppConfig
) -> None:
    async with committed_db.session() as s:
        await make_settings(s)
        a, b = await make_staff(s), await make_staff(s)
        await s.commit()
    app = _app_on_committed_db(committed_db, test_config)
    async with _http_client_for(a, app) as ca, _http_client_for(b, app) as cb:
        results = await run_concurrently(
            ca.post(STAFF_PATH, json={"email": b.email}),
            cb.post(STAFF_PATH, json={"email": a.email}),
        )
    for result in results:
        assert isinstance(result, httpx.Response) and result.status_code == 409
        assert result.json()["error_code"] == "ALREADY_STAFF"
