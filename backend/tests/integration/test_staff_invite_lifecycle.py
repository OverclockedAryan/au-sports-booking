"""Withdrawal, first Google sign-in and duplicate-add interleavings (#68)."""

import uuid
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.auth.google import get_google_verifier
from app.models import AuditLog, User
from app.models.enums import AuditAction, Role
from app.repositories import users
from tests.conftest import CommittedDb, make_test_config
from tests.factories import make_settings, make_staff
from tests.fake_google import GOOGLE_PATH, FakeGoogleVerifier, au_identity
from tests.integration.test_admin_staff_concurrency import (
    STAFF_PATH,
    _app_on_committed_db,
    _http_client_for,
)

pytestmark = [pytest.mark.db, pytest.mark.slow]
EMAIL = "invite.lifecycle@ahduni.edu.in"


@pytest.fixture
async def staff_app(committed_db: CommittedDb) -> tuple[FastAPI, User]:
    async with committed_db.session() as session:
        await make_settings(session)
        actor = await make_staff(session)
        await session.commit()
    return _app_on_committed_db(committed_db, make_test_config()), actor


async def _login(app: FastAPI, actor: User) -> httpx.Response:
    verifier = FakeGoogleVerifier(au_identity(email=EMAIL))
    app.dependency_overrides[get_google_verifier] = lambda: verifier
    async with _http_client_for(actor, app) as client:
        client.cookies.clear()
        return await client.post(GOOGLE_PATH, json={"id_token": "header.payload.sig"})


async def test_withdrawn_bootstrap_address_stays_student(
    committed_db: CommittedDb, staff_app: tuple[FastAPI, User]
) -> None:
    _, actor = staff_app
    app = _app_on_committed_db(committed_db, make_test_config(SUPER_ADMIN_EMAILS=EMAIL.upper()))
    async with _http_client_for(actor, app) as admin:
        added = await admin.post(STAFF_PATH, json={"email": EMAIL})
        assert added.status_code == 201
        user_id = added.json()["id"]
        assert (await admin.delete(f"{STAFF_PATH}/{user_id}")).status_code == 204
    login = await _login(app, actor)
    assert login.status_code == 200
    assert login.json()["id"] == user_id
    assert login.json()["role"] == "student"
    assert login.json()["permissions"] == []
    async with committed_db.session() as session:
        actions = await session.scalars(
            select(AuditLog.action_type).where(AuditLog.target_id == user_id)
        )
        assert sorted(actions) == [AuditAction.STAFF_ADDED.value, AuditAction.STAFF_REMOVED.value]


@pytest.mark.parametrize("operation", ["login", "repeat_login", "add"])
async def test_withdraw_after_insert_conflict_before_lock(
    staff_app: tuple[FastAPI, User],
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    committed_db: CommittedDb,
) -> None:
    app, actor = staff_app
    insert = users.insert_user_if_absent
    withdrawals = 0
    async with _http_client_for(actor, app) as admin:
        added = await admin.post(STAFF_PATH, json={"email": EMAIL})
        assert added.status_code == 201
        invite_id = added.json()["id"]

        async def withdraw(*args: Any, **kwargs: Any) -> uuid.UUID | None:
            nonlocal withdrawals, invite_id
            inserted = await insert(*args, **kwargs)
            if inserted is None:
                withdrawals += 1
                assert withdrawals <= 2
                assert (await admin.delete(f"{STAFF_PATH}/{invite_id}")).status_code == 204
            return inserted

        monkeypatch.setattr(users, "insert_user_if_absent", withdraw)
        if operation == "add":
            async with _http_client_for(actor, app) as client:
                conflict = await client.post(STAFF_PATH, json={"email": EMAIL})
            assert conflict.status_code == 409
            assert conflict.json()["error_code"] == "ALREADY_STAFF"
            async with committed_db.session() as session:
                assert await users.get_user_by_email(session, EMAIL) is None
        elif operation == "repeat_login":
            read = users.get_user_by_email

            async def reinvite(*args: Any, **kwargs: Any) -> User | None:
                nonlocal invite_id
                result = await read(*args, **kwargs)
                if result is None and withdrawals == 1:
                    replacement = await admin.post(STAFF_PATH, json={"email": EMAIL})
                    assert replacement.status_code == 201
                    invite_id = replacement.json()["id"]
                return result

            monkeypatch.setattr(users, "get_user_by_email", reinvite)
            unavailable = await _login(app, actor)
            assert unavailable.status_code == 503
            assert unavailable.json()["error_code"] == "SERVICE_UNAVAILABLE"
        else:
            login = await _login(app, actor)
            assert login.status_code == 200
            assert login.json()["role"] == "student"
            assert login.json()["id"] != invite_id
        assert withdrawals == (2 if operation == "repeat_login" else 1)


async def test_first_login_wins_add(
    staff_app: tuple[FastAPI, User], monkeypatch: pytest.MonkeyPatch, committed_db: CommittedDb
) -> None:
    app, actor = staff_app
    insert = users.insert_user_if_absent

    async def login_first(*args: Any, **kwargs: Any) -> uuid.UUID | None:
        monkeypatch.setattr(users, "insert_user_if_absent", insert)
        login = await _login(app, actor)
        assert login.status_code == 200 and login.json()["role"] == "student"
        return await insert(*args, **kwargs)

    monkeypatch.setattr(users, "insert_user_if_absent", login_first)
    async with _http_client_for(actor, app) as admin:
        response = await admin.post(STAFF_PATH, json={"email": EMAIL})
    assert response.status_code == 201
    assert not response.json()["pending_first_sign_in"]
    assert response.json()["role"] == Role.VIEW_ONLY.value
    async with committed_db.session() as session:
        audit = (await session.scalars(select(AuditLog))).one()
        assert audit.details["before"] == {"role": "student"}
