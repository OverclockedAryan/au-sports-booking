"""``GET /me`` re-issues a missing or unusable ``csrf_token`` cookie for a valid session (#84).

The SPA answers ``403 CSRF_FAILED`` by refetching ``GET /me`` and retrying the mutation once
(#84). That only recovers if ``GET /me`` gives the browser a token signed for the current
session again; the session cookie itself is never changed here (no sliding refresh).
"""

from datetime import timedelta
from http.cookies import SimpleCookie

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import CurrentUser
from app.auth.session import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    create_session_token,
    decode_session_token,
    new_csrf_token,
    verify_csrf_token,
)
from app.core.config import AppConfig
from app.core.time import now_utc
from tests.conftest import TEST_BASE_URL, TEST_COOKIE_DOMAIN, ClientAs, MakeUser

pytestmark = pytest.mark.db

ME_PATH = "/api/v1/me"
WHOAMI_PATH = "/api/v1/_test/csrf-reissue-whoami"


@pytest.fixture(autouse=True)
async def _default_settings(db_session: AsyncSession) -> None:
    """``GET /me`` reads the ``system_settings`` row."""
    await db_session.execute(text("INSERT INTO system_settings (id) VALUES (1)"))


@pytest.fixture(autouse=True)
def _protected_mutation(test_app: FastAPI) -> None:
    @test_app.post(WHOAMI_PATH)
    async def _whoami(user: CurrentUser) -> dict[str, str]:
        return {"id": str(user.id)}


def _set_cookies(resp: httpx.Response) -> dict[str, SimpleCookie]:
    cookies: dict[str, SimpleCookie] = {}
    for header in resp.headers.get_list("set-cookie"):
        parsed: SimpleCookie = SimpleCookie()
        parsed.load(header)
        for name in parsed:
            cookies[name] = parsed
    return cookies


def _session_jti(client: httpx.AsyncClient, config: AppConfig) -> str:
    claims = decode_session_token(client.cookies[SESSION_COOKIE], config)
    assert claims is not None
    return claims.jti


async def test_a_missing_csrf_cookie_is_reissued_for_the_session(
    make_user: MakeUser, client_as: ClientAs, test_config: AppConfig
) -> None:
    client = client_as(await make_user())
    jti = _session_jti(client, test_config)
    client.cookies.delete(CSRF_COOKIE, domain=TEST_COOKIE_DOMAIN)

    resp = await client.get(ME_PATH)

    assert resp.status_code == 200
    set_cookies = _set_cookies(resp)
    assert set(set_cookies) == {CSRF_COOKIE}, "the session cookie is never re-issued here"
    morsel = set_cookies[CSRF_COOKIE][CSRF_COOKIE]
    assert verify_csrf_token(morsel.value, jti, test_config)
    assert morsel["path"] == "/"
    assert morsel["samesite"].lower() == "lax"
    assert not morsel["httponly"], "the SPA must be able to read it"
    assert not morsel["domain"], "host-only, like every session cookie"
    max_age = int(morsel["max-age"])
    assert 0 < max_age <= test_config.JWT_EXPIRE_MINUTES * 60
    assert resp.headers["cache-control"] == "no-store"


async def test_the_reissued_token_lets_the_retried_mutation_through(
    make_user: MakeUser, client_as: ClientAs
) -> None:
    user = await make_user()
    client = client_as(user)
    client.cookies.delete(CSRF_COOKIE, domain=TEST_COOKIE_DOMAIN)
    del client.headers["X-CSRF-Token"]

    refused = await client.post(WHOAMI_PATH)
    assert refused.status_code == 403
    assert refused.json()["error_code"] == "CSRF_FAILED"

    await client.get(ME_PATH)
    token = client.cookies[CSRF_COOKIE]
    retried = await client.post(WHOAMI_PATH, headers={"X-CSRF-Token": token})

    assert retried.status_code == 200
    assert retried.json() == {"id": str(user.id)}


@pytest.mark.parametrize(
    "bad_value",
    ["", "garbage", "forged.token", "a" * 300, "a.b.c", "%00.%00"],
    ids=["empty", "no-dot", "forged", "oversized", "two-dots", "encoded-nul"],
)
async def test_an_unusable_csrf_cookie_is_replaced(
    make_user: MakeUser, client_as: ClientAs, test_config: AppConfig, bad_value: str
) -> None:
    client = client_as(await make_user())
    jti = _session_jti(client, test_config)
    client.cookies.set(CSRF_COOKIE, bad_value, domain=TEST_COOKIE_DOMAIN)

    resp = await client.get(ME_PATH)

    assert resp.status_code == 200
    morsel = _set_cookies(resp)[CSRF_COOKIE][CSRF_COOKIE]
    assert verify_csrf_token(morsel.value, jti, test_config)


async def test_a_token_signed_for_another_session_is_replaced(
    make_user: MakeUser, client_as: ClientAs, test_config: AppConfig
) -> None:
    alice, bob = await make_user(), await make_user()
    alice_client, bob_client = client_as(alice), client_as(bob)
    alice_jti = _session_jti(alice_client, test_config)
    alice_client.cookies.set(
        CSRF_COOKIE, bob_client.cookies[CSRF_COOKIE], domain=TEST_COOKIE_DOMAIN
    )

    resp = await alice_client.get(ME_PATH)

    morsel = _set_cookies(resp)[CSRF_COOKIE][CSRF_COOKIE]
    assert verify_csrf_token(morsel.value, alice_jti, test_config)
    assert morsel.value != bob_client.cookies[CSRF_COOKIE]


async def test_a_valid_csrf_cookie_is_left_alone(make_user: MakeUser, client_as: ClientAs) -> None:
    client = client_as(await make_user())

    resp = await client.get(ME_PATH)

    assert resp.status_code == 200
    assert "set-cookie" not in resp.headers


async def test_without_a_session_nothing_is_issued_and_both_cookies_are_cleared(
    test_app: FastAPI,
) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app), base_url=TEST_BASE_URL
    ) as client:
        resp = await client.get(ME_PATH)

    assert resp.status_code == 401
    cookies = _set_cookies(resp)
    assert set(cookies) == {SESSION_COOKIE, CSRF_COOKIE}
    for name in (SESSION_COOKIE, CSRF_COOKIE):
        assert cookies[name][name].value == ""
        assert cookies[name][name]["max-age"] == "0"


async def test_the_reissued_cookie_never_outlives_the_session(
    make_user: MakeUser, test_app: FastAPI, test_config: AppConfig
) -> None:
    user = await make_user()
    token, jti = create_session_token(user.id, test_config)
    claims = decode_session_token(token, test_config)
    assert claims is not None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app), base_url=TEST_BASE_URL
    ) as client:
        client.cookies.set(SESSION_COOKIE, token, domain=TEST_COOKIE_DOMAIN)
        resp = await client.get(ME_PATH)

    morsel = _set_cookies(resp)[CSRF_COOKIE][CSRF_COOKIE]
    remaining = claims.expires_at - now_utc()
    assert int(morsel["max-age"]) <= int(remaining.total_seconds()) + 1
    assert remaining <= timedelta(minutes=test_config.JWT_EXPIRE_MINUTES)
    assert verify_csrf_token(morsel.value, jti, test_config)
    assert new_csrf_token(jti, test_config) != morsel.value, "a fresh random nonce each time"
