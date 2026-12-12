"""Unit tests for POST /auth/logout and get_current_user's 401 path, without a database (#25).

Mutations send an allowed ``Origin`` (and, with a valid session, the CSRF token), as the SPA does;
the CSRF and Origin rules themselves are tested in ``test_csrf.py`` (#27).
"""

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.auth.dependencies import CurrentUser
from app.auth.session import CSRF_COOKIE, SESSION_COOKIE, create_session_token, new_csrf_token
from app.core.config import AppConfig
from app.db.session import get_session
from app.main import create_app
from tests.conftest import TEST_BASE_URL, make_test_config, parse_set_cookies

LOGOUT_PATH = "/api/v1/auth/logout"
SESSION_ENDED = {
    "error_code": "UNAUTHENTICATED",
    "message": "Your session has ended. Please sign in again.",
}


def _cleared(cookie_secure: bool) -> dict[str, tuple[str, set[str]]]:
    secure = {"secure"} if cookie_secure else set()
    return {
        SESSION_COOKIE: ('""', {"httponly", "max-age=0", "path=/", "samesite=lax", *secure}),
        CSRF_COOKIE: ('""', {"max-age=0", "path=/", "samesite=lax", *secure}),
    }


def _client(app: FastAPI, cookies: dict[str, str] | None = None) -> httpx.AsyncClient:
    config: AppConfig = app.state.config
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=TEST_BASE_URL,
        cookies=cookies,
        headers={"Origin": config.CORS_ORIGINS[0]},
    )


@pytest.mark.parametrize("cookie_secure", [False, True])
async def test_logout_returns_204_and_clears_both_cookies(cookie_secure: bool) -> None:
    config = make_test_config(COOKIE_SECURE=cookie_secure)
    token, jti = create_session_token(uuid4(), config)
    csrf = new_csrf_token(jti, config)

    async with _client(create_app(config), {SESSION_COOKIE: token, CSRF_COOKIE: csrf}) as client:
        resp = await client.post(LOGOUT_PATH, headers={"X-CSRF-Token": csrf})

    assert resp.status_code == 204
    assert resp.content == b""
    assert resp.headers["cache-control"] == "no-store"
    assert parse_set_cookies(resp.headers.get_list("set-cookie")) == _cleared(cookie_secure)
    assert "X-Request-ID" in resp.headers


@pytest.mark.parametrize(
    "cookies",
    [None, {SESSION_COOKIE: "not-a-jwt"}, {SESSION_COOKIE: "", CSRF_COOKIE: "x.y"}],
    ids=["no-cookie", "invalid-cookie", "empty-cookie"],
)
async def test_logout_is_idempotent_without_a_valid_session(
    test_config: AppConfig, cookies: dict[str, str] | None
) -> None:
    async with _client(create_app(test_config), cookies) as client:
        first = await client.post(LOGOUT_PATH)
        second = await client.post(LOGOUT_PATH)

    for resp in (first, second):
        assert resp.status_code == 204
        assert resp.headers["cache-control"] == "no-store"
        assert parse_set_cookies(resp.headers.get_list("set-cookie")) == _cleared(False)


async def test_logout_only_accepts_post(test_config: AppConfig) -> None:
    async with _client(create_app(test_config)) as client:
        resp = await client.get(LOGOUT_PATH)

    assert resp.status_code == 405
    assert resp.json()["error_code"] == "METHOD_NOT_ALLOWED"


class _UnusedSession:
    """Stand-in session that fails the test if the database is queried."""

    async def get(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("an invalid session cookie must not reach the database")


def _protected_app(config: AppConfig) -> FastAPI:
    app = create_app(config)

    async def _session() -> AsyncIterator[_UnusedSession]:
        yield _UnusedSession()

    app.dependency_overrides[get_session] = _session

    @app.get("/api/v1/_test/whoami")
    async def _whoami(user: CurrentUser) -> dict[str, str]:
        return {"id": str(user.id)}

    return app


@pytest.mark.parametrize(
    "cookies",
    [None, {SESSION_COOKIE: ""}, {SESSION_COOKIE: "garbage"}, {CSRF_COOKIE: "only.csrf"}],
    ids=["no-cookie", "empty-cookie", "garbage-cookie", "csrf-only"],
)
@pytest.mark.parametrize("cookie_secure", [False, True])
async def test_invalid_session_gets_401_envelope_and_clears_cookies_without_db(
    cookie_secure: bool, cookies: dict[str, str] | None
) -> None:
    app = _protected_app(make_test_config(COOKIE_SECURE=cookie_secure))

    async with _client(app, cookies) as client:
        resp = await client.get("/api/v1/_test/whoami")

    assert resp.status_code == 401
    assert resp.json() == SESSION_ENDED
    assert resp.headers["cache-control"] == "no-store"
    assert parse_set_cookies(resp.headers.get_list("set-cookie")) == _cleared(cookie_secure)


def _two_valid_session_headers(config: AppConfig, layout: str) -> list[tuple[str, str]]:
    first, _ = create_session_token(uuid4(), config)
    second, _ = create_session_token(uuid4(), config)
    if layout == "same-token-twice":
        return [("cookie", f"{SESSION_COOKIE}={first}; {SESSION_COOKIE}={first}")]
    if layout == "two-cookie-headers":
        return [("cookie", f"{SESSION_COOKIE}={first}"), ("cookie", f"{SESSION_COOKIE}={second}")]
    return [("cookie", f"{SESSION_COOKIE}={first}; {CSRF_COOKIE}=a.b; {SESSION_COOKIE}={second}")]


@pytest.mark.parametrize("layout", ["one-header", "same-token-twice", "two-cookie-headers"])
async def test_duplicate_session_cookies_get_401_without_db(
    test_config: AppConfig, layout: str, caplog: pytest.LogCaptureFixture
) -> None:
    app = _protected_app(test_config)
    headers = _two_valid_session_headers(test_config, layout)

    async with _client(app) as client:
        resp = await client.get("/api/v1/_test/whoami", headers=headers)

    assert resp.status_code == 401
    assert resp.json() == SESSION_ENDED
    assert resp.headers["cache-control"] == "no-store"
    assert parse_set_cookies(resp.headers.get_list("set-cookie")) == _cleared(False)
    warnings = [r for r in caplog.records if r.name == "app.auth.dependencies"]
    assert [r.getMessage() for r in warnings] == [
        "Refused a request carrying more than one session cookie"
    ]
    assert SESSION_COOKIE + "=" not in caplog.text
