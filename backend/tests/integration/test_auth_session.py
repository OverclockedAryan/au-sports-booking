"""Integration tests for get_current_user, the session cookie and the client_as helper (#25)."""

import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
import time_machine
from fastapi import FastAPI, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import CurrentUser
from app.auth.session import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    create_session_token,
    decode_session_token,
    verify_csrf_token,
)
from app.core.config import AppConfig
from app.models.enums import Role, VerificationStatus
from app.models.user import User
from tests.conftest import TEST_BASE_URL, ClientAs, MakeUser, parse_set_cookies

pytestmark = pytest.mark.db

WHOAMI_PATH = "/api/v1/_test/whoami"
ECHO_PATH = "/api/v1/_test/echo"
SESSION_ENDED = {
    "error_code": "UNAUTHENTICATED",
    "message": "Your session has ended. Please sign in again.",
}


@pytest.fixture(autouse=True)
def _protected_routes(test_app: FastAPI) -> None:
    """Add a protected route and a request echo to the app ``client_as`` talks to."""

    @test_app.get(WHOAMI_PATH)
    async def _whoami(user: CurrentUser) -> dict[str, str]:
        return {
            "id": str(user.id),
            "role": user.role,
            "verification_status": user.verification_status,
        }

    @test_app.post(ECHO_PATH)
    async def _echo(request: Request, user: CurrentUser) -> dict[str, str | None]:
        return {
            "session_cookie": request.cookies.get(SESSION_COOKIE),
            "csrf_cookie": request.cookies.get(CSRF_COOKIE),
            "csrf_header": request.headers.get("x-csrf-token"),
            "origin": request.headers.get("origin"),
        }


def _client(app: FastAPI, cookies: dict[str, str] | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=TEST_BASE_URL, cookies=cookies
    )


def _assert_session_ended(resp: httpx.Response) -> None:
    assert resp.status_code == 401
    assert resp.json() == SESSION_ENDED
    assert resp.headers["cache-control"] == "no-store"
    cookies = parse_set_cookies(resp.headers.get_list("set-cookie"))
    assert set(cookies) == {SESSION_COOKIE, CSRF_COOKIE}
    for _, attributes in cookies.values():
        assert "max-age=0" in attributes


async def test_valid_cookie_returns_the_user(make_user: MakeUser, client_as: ClientAs) -> None:
    user = await make_user()

    resp = await client_as(user).get(WHOAMI_PATH)

    assert resp.status_code == 200
    assert resp.json() == {
        "id": str(user.id),
        "role": "student",
        "verification_status": "PENDING",
    }
    assert "set-cookie" not in resp.headers


async def test_no_cookie_is_unauthenticated(test_app: FastAPI) -> None:
    async with _client(test_app) as client:
        resp = await client.get(WHOAMI_PATH)

    _assert_session_ended(resp)


async def test_tampered_cookie_is_unauthenticated(
    test_app: FastAPI, test_config: AppConfig, make_user: MakeUser
) -> None:
    user = await make_user()
    token, _ = create_session_token(user.id, test_config)
    header, payload, signature = token.split(".")
    tampered = f"{header}.{payload}.{signature[:-2]}{'AA' if signature[-2:] != 'AA' else 'BB'}"

    async with _client(test_app, {SESSION_COOKIE: tampered}) as client:
        resp = await client.get(WHOAMI_PATH)

    _assert_session_ended(resp)


async def test_expired_cookie_is_unauthenticated(
    test_app: FastAPI, test_config: AppConfig, make_user: MakeUser
) -> None:
    user = await make_user()
    issued = datetime.now(UTC) - timedelta(minutes=test_config.JWT_EXPIRE_MINUTES, seconds=60)
    with time_machine.travel(issued, tick=False):
        token, _ = create_session_token(user.id, test_config)

    async with _client(test_app, {SESSION_COOKIE: token}) as client:
        resp = await client.get(WHOAMI_PATH)

    _assert_session_ended(resp)


async def test_token_for_a_deleted_user_is_unauthenticated(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs
) -> None:
    user = await make_user()
    client = client_as(user)
    assert (await client.get(WHOAMI_PATH)).status_code == 200

    await db_session.delete(user)
    await db_session.flush()
    resp = await client.get(WHOAMI_PATH)

    _assert_session_ended(resp)
    # The client honoured the cleared cookies.
    assert client.cookies.get(SESSION_COOKIE) is None
    assert client.cookies.get(CSRF_COOKIE) is None


async def test_logout_signs_the_client_out(make_user: MakeUser, client_as: ClientAs) -> None:
    user = await make_user()
    client = client_as(user)
    assert (await client.get(WHOAMI_PATH)).status_code == 200

    logout = await client.post("/api/v1/auth/logout")
    resp = await client.get(WHOAMI_PATH)

    assert logout.status_code == 204
    assert client.cookies.get(SESSION_COOKIE) is None
    assert client.cookies.get(CSRF_COOKIE) is None
    _assert_session_ended(resp)


async def test_two_valid_session_cookies_are_unauthenticated(
    test_app: FastAPI, test_config: AppConfig, make_user: MakeUser
) -> None:
    # A sibling *.ahduni.edu.in site can plant its own valid session with Domain=ahduni.edu.in;
    # the browser then sends both, and the parsed cookies would keep only the last one.
    victim = await make_user()
    attacker = await make_user()
    victim_token, _ = create_session_token(victim.id, test_config)
    attacker_token, _ = create_session_token(attacker.id, test_config)
    cookie = f"{SESSION_COOKIE}={victim_token}; {SESSION_COOKIE}={attacker_token}"

    async with _client(test_app) as client:
        resp = await client.get(WHOAMI_PATH, headers={"Cookie": cookie})

    _assert_session_ended(resp)


async def test_similarly_named_cookies_do_not_count_as_duplicates(
    test_app: FastAPI, test_config: AppConfig, make_user: MakeUser
) -> None:
    user = await make_user()
    token, _ = create_session_token(user.id, test_config)
    cookie = f"{SESSION_COOKIE}_old=x; my{SESSION_COOKIE}=y; {SESSION_COOKIE}={token}"

    async with _client(test_app) as client:
        resp = await client.get(WHOAMI_PATH, headers={"Cookie": cookie})

    assert resp.status_code == 200
    assert resp.json()["id"] == str(user.id)


async def test_token_for_an_unknown_user_is_unauthenticated(
    test_app: FastAPI, test_config: AppConfig
) -> None:
    token, _ = create_session_token(uuid4(), test_config)

    async with _client(test_app, {SESSION_COOKIE: token}) as client:
        resp = await client.get(WHOAMI_PATH)

    _assert_session_ended(resp)


async def test_role_change_is_visible_on_the_next_request_with_the_same_cookie(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs
) -> None:
    user = await make_user()
    client = client_as(user)
    assert (await client.get(WHOAMI_PATH)).json()["role"] == "student"

    # Plain SQL, so the session's cached User object is not updated by the ORM.
    await db_session.execute(
        text(
            "UPDATE users SET role = 'super_admin', verification_status = 'APPROVED' WHERE id = :id"
        ),
        {"id": user.id},
    )
    resp = await client.get(WHOAMI_PATH)

    assert resp.status_code == 200
    assert resp.json()["role"] == "super_admin"
    assert resp.json()["verification_status"] == "APPROVED"


async def test_verification_change_is_visible_on_the_next_request(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs
) -> None:
    user = await make_user(verification_status=VerificationStatus.APPROVED)
    client = client_as(user)
    assert (await client.get(WHOAMI_PATH)).json()["verification_status"] == "APPROVED"

    await db_session.execute(
        text("UPDATE users SET verification_status = 'REVOKED' WHERE id = :id"), {"id": user.id}
    )
    resp = await client.get(WHOAMI_PATH)

    assert resp.json()["verification_status"] == "REVOKED"


async def test_access_log_carries_the_user_id(
    make_user: MakeUser, client_as: ClientAs, caplog: pytest.LogCaptureFixture
) -> None:
    user = await make_user()

    with caplog.at_level(logging.INFO, logger="app.access"):
        await client_as(user).get(WHOAMI_PATH)

    [record] = [r for r in caplog.records if r.name == "app.access"]
    assert record.__dict__["user_id"] == str(user.id)
    assert record.__dict__["route"] == WHOAMI_PATH


async def test_access_log_has_no_user_id_when_unauthenticated(
    test_app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="app.access"):
        async with _client(test_app, {SESSION_COOKIE: "garbage"}) as client:
            await client.get(WHOAMI_PATH)

    [record] = [r for r in caplog.records if r.name == "app.access"]
    assert record.__dict__["status"] == 401
    assert "user_id" not in record.__dict__


async def test_client_as_sends_matching_session_csrf_and_origin(
    test_config: AppConfig, make_user: MakeUser, client_as: ClientAs
) -> None:
    user = await make_user(role=Role.RECEPTION_ADMIN)

    resp = await client_as(user).post(ECHO_PATH)

    assert resp.status_code == 200
    echoed = resp.json()
    assert echoed["session_cookie"] is not None
    claims = decode_session_token(echoed["session_cookie"], test_config)
    assert claims is not None
    assert claims.user_id == user.id
    assert echoed["csrf_header"] == echoed["csrf_cookie"]
    assert verify_csrf_token(echoed["csrf_header"], claims.jti, test_config)
    assert echoed["origin"] in test_config.CORS_ORIGINS


async def test_make_user_defaults(make_user: MakeUser) -> None:
    student = await make_user()
    approved = await make_user(verification_status=VerificationStatus.APPROVED)
    staff = await make_user(role=Role.VIEW_ONLY, full_name=None)

    assert (student.role, student.verification_status) == (Role.STUDENT, "PENDING")
    assert student.verified_until is None
    assert student.email.endswith("@ahduni.edu.in")
    assert approved.verified_until is not None
    assert (staff.role, staff.verification_status) == (Role.VIEW_ONLY, "APPROVED")
    assert staff.verified_until is None
    assert staff.full_name is None
    assert len({student.email, approved.email, staff.email}) == 3
    assert isinstance(student, User)
