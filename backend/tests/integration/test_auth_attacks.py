"""Adversarial sign-in and session requests against PostgreSQL, kept as regression tests.

Google claims arrive through ``FakeGoogleVerifier`` (the token checks are unit-tested), so these
tests aim at what happens after a token is accepted: odd characters in the claims, session
fixation and replay, cookies that are not ours, and the documented limits of stateless sessions.
"""

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.google import get_google_verifier
from app.auth.session import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    create_session_token,
    decode_session_token,
    new_csrf_token,
)
from app.core.config import AppConfig
from app.models.enums import Role
from app.models.user import User
from tests.conftest import TEST_BASE_URL, TEST_COOKIE_DOMAIN, MakeUser, parse_set_cookies
from tests.fake_google import GOOGLE_PATH, FakeGoogleVerifier, au_identity

pytestmark = pytest.mark.db

ME_PATH = "/api/v1/me"
LOGOUT_PATH = "/api/v1/auth/logout"
ALLOWED_ORIGIN = "http://localhost:5173"
TOKEN = "header.payload.signature"  # noqa: S105 (the fake verifier ignores it)
DOMAIN_RESTRICTED = {
    "error_code": "DOMAIN_RESTRICTED",
    "message": "Please sign in with your @ahduni.edu.in account.",
}
UNAUTHENTICATED = {
    "error_code": "UNAUTHENTICATED",
    "message": "Your session has ended. Please sign in again.",
}


@pytest.fixture(autouse=True)
async def _default_settings(db_session: AsyncSession) -> None:
    await db_session.execute(text("INSERT INTO system_settings (id) VALUES (1)"))


@pytest.fixture
def verifier(test_app: FastAPI) -> FakeGoogleVerifier:
    fake = FakeGoogleVerifier()
    test_app.dependency_overrides[get_google_verifier] = lambda: fake
    return fake


@pytest.fixture
async def browser(
    test_app: FastAPI, verifier: FakeGoogleVerifier
) -> AsyncIterator[httpx.AsyncClient]:
    """A browser-like client: the SPA's Origin, no cookies until it signs in."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app, raise_app_exceptions=False),
        base_url=TEST_BASE_URL,
        headers={"Origin": ALLOWED_ORIGIN},
    ) as client:
        yield client


async def _user_count(db_session: AsyncSession) -> int:
    return (await db_session.execute(select(func.count()).select_from(User))).scalar_one()


def _session_token(resp: httpx.Response) -> str:
    return parse_set_cookies(resp.headers.get_list("set-cookie"))[SESSION_COOKIE][0]


# --- Characters in Google's claims that PostgreSQL cannot store ------------------------------


@pytest.mark.parametrize(
    "email",
    [
        pytest.param("aarav\x00@ahduni.edu.in", id="nul-in-local-part"),
        pytest.param("aarav@ahduni.edu.in\x00", id="nul-after-domain"),
        pytest.param("aarav\ud800@ahduni.edu.in", id="lone-surrogate"),
        pytest.param("aarav\x07@ahduni.edu.in", id="control-character"),
        pytest.param("aarav\u200b@ahduni.edu.in", id="zero-width-space"),
    ],
)
async def test_an_email_with_unprintable_characters_is_refused_not_a_500(
    browser: httpx.AsyncClient,
    verifier: FakeGoogleVerifier,
    db_session: AsyncSession,
    email: str,
) -> None:
    verifier.result = au_identity(email=email)

    resp = await browser.post(GOOGLE_PATH, json={"id_token": TOKEN})

    assert resp.status_code == 403
    assert resp.json() == DOMAIN_RESTRICTED
    assert "set-cookie" not in resp.headers
    assert await _user_count(db_session) == 0


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("Aarav\x00 Patel", "Aarav Patel", id="nul"),
        pytest.param("Aarav \ud800Patel", "Aarav Patel", id="lone-surrogate"),
        pytest.param("\x00\x00", "aarav.p", id="only-nul-falls-back-to-local-part"),
    ],
)
async def test_a_google_name_with_characters_postgres_cannot_store_is_cleaned_not_a_500(
    browser: httpx.AsyncClient,
    verifier: FakeGoogleVerifier,
    db_session: AsyncSession,
    name: str,
    expected: str,
) -> None:
    verifier.result = au_identity(name=name, given_name=None, family_name=None)

    resp = await browser.post(GOOGLE_PATH, json={"id_token": TOKEN})

    assert resp.status_code == 200, resp.text
    assert resp.json()["full_name"] == expected
    stored = await db_session.scalar(
        select(User.full_name).where(User.email == "aarav.p@ahduni.edu.in")
    )
    assert stored == expected


async def test_html_in_a_google_name_is_stored_and_returned_as_plain_text(
    browser: httpx.AsyncClient, verifier: FakeGoogleVerifier
) -> None:
    name = "<img src=x onerror=alert(1)> Patel"
    verifier.result = au_identity(name=name)

    resp = await browser.post(GOOGLE_PATH, json={"id_token": TOKEN})

    assert resp.status_code == 200
    assert resp.json()["full_name"] == name
    assert resp.headers["content-type"] == "application/json"


async def test_a_non_ascii_email_never_lands_in_another_users_row(
    browser: httpx.AsyncClient,
    verifier: FakeGoogleVerifier,
    make_user: MakeUser,
) -> None:
    victim = await make_user(role=Role.SUPER_ADMIN, email="kiran@ahduni.edu.in")
    verifier.result = au_identity(email="\u212airan@ahduni.edu.in")

    resp = await browser.post(GOOGLE_PATH, json={"id_token": TOKEN})

    assert resp.status_code == 403
    assert resp.json()["error_code"] == "DOMAIN_RESTRICTED"
    assert resp.json().get("id") != str(victim.id)


# --- Session fixation, replay and rotation ---------------------------------------------------


async def test_signing_in_over_another_users_session_replaces_it(
    browser: httpx.AsyncClient,
    test_config: AppConfig,
    make_user: MakeUser,
) -> None:
    """Fixation: a session planted before sign-in is replaced, never kept or reused."""
    planted_user = await make_user(email="planter@ahduni.edu.in")
    planted, planted_jti = create_session_token(planted_user.id, test_config)
    browser.cookies.set(SESSION_COOKIE, planted, domain=TEST_COOKIE_DOMAIN)
    browser.cookies.set(
        CSRF_COOKIE, new_csrf_token(planted_jti, test_config), domain=TEST_COOKIE_DOMAIN
    )

    # No X-CSRF-Token: sign-in is the one exempt route, the Origin check still applies.
    resp = await browser.post(GOOGLE_PATH, json={"id_token": TOKEN})

    assert resp.status_code == 200
    assert resp.json()["email"] == "aarav.p@ahduni.edu.in"
    claims = decode_session_token(_session_token(resp), test_config)
    assert claims is not None
    assert claims.user_id != planted_user.id
    assert claims.jti != planted_jti
    me = await browser.get(ME_PATH)
    assert me.json()["email"] == "aarav.p@ahduni.edu.in"


async def test_sign_in_from_another_origin_is_refused_even_with_a_session(
    browser: httpx.AsyncClient,
    verifier: FakeGoogleVerifier,
    test_config: AppConfig,
    make_user: MakeUser,
    db_session: AsyncSession,
) -> None:
    """Login CSRF: a cross-site form cannot swap the victim into the attacker's account."""
    victim = await make_user(email="victim@ahduni.edu.in")
    token, _ = create_session_token(victim.id, test_config)
    browser.cookies.set(SESSION_COOKIE, token, domain=TEST_COOKIE_DOMAIN)

    for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"}):
        resp = await browser.post(GOOGLE_PATH, json={"id_token": TOKEN}, headers=headers)
        assert resp.status_code == 403
        assert resp.json()["error_code"] == "CSRF_FAILED"
        assert "set-cookie" not in resp.headers
    assert verifier.tokens == []
    assert await _user_count(db_session) == 1


async def test_a_logged_out_token_still_works_until_exp_as_documented(
    browser: httpx.AsyncClient, test_config: AppConfig
) -> None:
    """auth.md "Limits": logout clears cookies but cannot revoke a copied stateless JWT."""
    signed_in = await browser.post(GOOGLE_PATH, json={"id_token": TOKEN})
    copied = _session_token(signed_in)
    csrf = parse_set_cookies(signed_in.headers.get_list("set-cookie"))[CSRF_COOKIE][0]

    logout = await browser.post(LOGOUT_PATH, headers={"X-CSRF-Token": csrf})
    assert logout.status_code == 204
    assert (await browser.get(ME_PATH)).status_code == 401

    browser.cookies.set(SESSION_COOKIE, copied, domain=TEST_COOKIE_DOMAIN)
    assert (await browser.get(ME_PATH)).status_code == 200


async def test_two_sign_ins_give_two_independent_sessions(
    browser: httpx.AsyncClient, test_config: AppConfig
) -> None:
    first = _session_token(await browser.post(GOOGLE_PATH, json={"id_token": TOKEN}))
    second = _session_token(await browser.post(GOOGLE_PATH, json={"id_token": TOKEN}))

    first_claims = decode_session_token(first, test_config)
    second_claims = decode_session_token(second, test_config)
    assert first_claims is not None
    assert second_claims is not None
    assert first_claims.user_id == second_claims.user_id
    assert first_claims.jti != second_claims.jti


# --- Cookies that are not a session ------------------------------------------------------------


@pytest.mark.parametrize(
    "cookie_header",
    [
        pytest.param("au_session=" + "A" * 8000, id="oversized"),
        pytest.param('au_session="quoted.value.here"', id="quoted"),
        pytest.param("au_session=\u00e9\u00e9\u00e9".encode("latin-1"), id="latin-1-bytes"),
        pytest.param(b"au_session=\xff\xfe.\x80.\x81", id="high-bytes"),
        pytest.param("au_session=; csrf_token=x", id="empty"),
        pytest.param("AU_SESSION=whatever", id="other-case-name"),
        pytest.param("au_session", id="no-equals"),
        pytest.param("x=1;;;; ;au_session=a.b.c", id="junk-separators"),
    ],
)
async def test_cookies_that_are_not_a_session_get_401_never_500(
    test_app: FastAPI, cookie_header: str | bytes
) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app, raise_app_exceptions=False),
        base_url=TEST_BASE_URL,
    ) as client:
        raw = cookie_header if isinstance(cookie_header, bytes) else cookie_header.encode("latin-1")
        resp = await client.get(ME_PATH, headers={b"Cookie": raw})

    assert resp.status_code == 401
    assert resp.json() == UNAUTHENTICATED
    assert resp.headers["cache-control"] == "no-store"


async def test_a_session_split_across_two_cookie_headers_is_not_accepted_twice(
    test_app: FastAPI, test_config: AppConfig, make_user: MakeUser
) -> None:
    """Two Cookie headers, each with a valid ``au_session`` of a different user: refused."""
    alice = await make_user(email="alice@ahduni.edu.in")
    bob = await make_user(email="bob@ahduni.edu.in")
    alice_token, _ = create_session_token(alice.id, test_config)
    bob_token, _ = create_session_token(bob.id, test_config)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app), base_url=TEST_BASE_URL
    ) as client:
        resp = await client.get(
            ME_PATH,
            headers=[
                ("Cookie", f"{SESSION_COOKIE}={alice_token}"),
                ("Cookie", f"{SESSION_COOKIE}={bob_token}"),
            ],
        )

    assert resp.status_code == 401
    assert resp.json() == UNAUTHENTICATED


async def test_me_refuses_other_methods(
    test_app: FastAPI, test_config: AppConfig, make_user: MakeUser
) -> None:
    user = await make_user()
    token, jti = create_session_token(user.id, test_config)
    csrf = new_csrf_token(jti, test_config)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app),
        base_url=TEST_BASE_URL,
        headers={"Origin": ALLOWED_ORIGIN, "X-CSRF-Token": csrf},
        cookies={SESSION_COOKIE: token, CSRF_COOKIE: csrf},
    ) as client:
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            resp = await client.request(method, ME_PATH, json={"role": "super_admin"})
            assert resp.status_code == 405, method

    assert user.role == Role.STUDENT
