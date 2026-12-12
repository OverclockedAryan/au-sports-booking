"""HTTP-level tests for the CSRF middleware: Origin check and signed double-submit token (#27).

No database: the middleware only checks the session JWT's signature, and the dummy routes do not
load a user (except ``NEEDS_USER_PATH``, which is only called without a valid session).
"""

import logging
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import SecretStr
from starlette.datastructures import Headers

from app.auth.dependencies import CurrentUser
from app.auth.session import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    create_session_token,
    new_csrf_token,
    verify_csrf_token,
)
from app.core.config import AppConfig
from app.core.errors import UnhandledExceptionMiddleware
from app.core.logging import AccessLogMiddleware
from app.core.request_id import RequestIdMiddleware
from app.db.session import get_session
from app.main import create_app
from app.middleware.csrf import (
    TOKEN_EXEMPT_ROUTES,
    CsrfMiddleware,
    loggable_origin,
    request_origin,
)
from tests.conftest import TEST_BASE_URL, make_test_config, parse_set_cookies

ALLOWED_ORIGIN = "http://localhost:5173"
OTHER_ALLOWED_ORIGIN = "http://localhost:8080"
EVIL_ORIGIN = "https://evil.example"

MUTATE_PATH = "/api/v1/_test/mutate"
UPLOAD_PATH = "/api/v1/_test/upload"
NEEDS_USER_PATH = "/api/v1/_test/needs-user"
GOOGLE_PATH = "/api/v1/auth/google"
LOGOUT_PATH = "/api/v1/auth/logout"

CSRF_FAILED = {"error_code": "CSRF_FAILED", "message": "Please refresh the page and try again."}
SESSION_ENDED = {
    "error_code": "UNAUTHENTICATED",
    "message": "Your session has ended. Please sign in again.",
}
MUTATING_METHODS = ["POST", "PUT", "PATCH", "DELETE"]


class _UnusedSession:
    """Stand-in session that fails the test if the database is queried."""

    async def get(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("these tests must not reach the database")


def _make_app(config: AppConfig, calls: list[str] | None = None) -> FastAPI:
    """App under test with dummy routes; each handler appends its name to ``calls``."""
    app = create_app(config)
    seen = calls if calls is not None else []

    async def _session() -> AsyncIterator[_UnusedSession]:
        yield _UnusedSession()

    app.dependency_overrides[get_session] = _session

    @app.api_route(MUTATE_PATH, methods=["GET", "HEAD", *MUTATING_METHODS])
    async def _mutate(request: Request) -> dict[str, str]:
        seen.append("mutate")
        return {"method": request.method}

    @app.post(UPLOAD_PATH)
    async def _upload(request: Request) -> dict[str, object]:
        seen.append("upload")
        body = await request.body()
        return {"size": len(body), "has_file": b'filename="front.webp"' in body}

    @app.post(NEEDS_USER_PATH)
    async def _needs_user(user: CurrentUser) -> dict[str, str]:
        seen.append("needs-user")
        return {"id": str(user.id)}

    # Sign-in itself is #24; a dummy at the exact path exercises the token exemption.
    @app.post(GOOGLE_PATH)
    async def _google() -> dict[str, bool]:
        seen.append("google")
        return {"signed_in": True}

    return app


def _session_cookies(config: AppConfig) -> tuple[dict[str, str], str]:
    """Return cookies for a valid session and the matching CSRF token."""
    token, jti = create_session_token(uuid4(), config)
    csrf = new_csrf_token(jti, config)
    return {SESSION_COOKIE: token, CSRF_COOKIE: csrf}, csrf


def _client(app: FastAPI, cookies: dict[str, str] | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=TEST_BASE_URL, cookies=cookies
    )


def _assert_csrf_failed(resp: httpx.Response) -> None:
    assert resp.status_code == 403
    assert resp.json() == CSRF_FAILED
    assert "set-cookie" not in resp.headers


# --- Safe methods ----------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_safe_methods_are_never_checked(test_config: AppConfig, method: str) -> None:
    calls: list[str] = []
    cookies, _ = _session_cookies(test_config)

    async with _client(_make_app(test_config, calls), cookies) as client:
        # Valid session, no token, a disallowed Origin: still not checked.
        resp = await client.request(method, MUTATE_PATH, headers={"Origin": EVIL_ORIGIN})

    assert resp.status_code == 200
    assert calls == ["mutate"]


async def test_options_is_never_checked(test_config: AppConfig) -> None:
    cookies, _ = _session_cookies(test_config)

    async with _client(_make_app(test_config), cookies) as client:
        # Not a CORS preflight (no Access-Control-Request-Method), so the router answers.
        resp = await client.options(MUTATE_PATH)

    assert resp.status_code == 405
    assert resp.json()["error_code"] == "METHOD_NOT_ALLOWED"


# --- Token check ------------------------------------------------------------------------------


@pytest.mark.parametrize("method", MUTATING_METHODS)
async def test_correct_token_and_allowed_origin_pass(test_config: AppConfig, method: str) -> None:
    calls: list[str] = []
    cookies, csrf = _session_cookies(test_config)

    async with _client(_make_app(test_config, calls), cookies) as client:
        resp = await client.request(
            method, MUTATE_PATH, headers={"Origin": ALLOWED_ORIGIN, "X-CSRF-Token": csrf}
        )

    assert resp.status_code == 200
    assert resp.json() == {"method": method}
    assert calls == ["mutate"]


async def test_every_configured_origin_is_allowed(test_config: AppConfig) -> None:
    cookies, csrf = _session_cookies(test_config)

    async with _client(_make_app(test_config), cookies) as client:
        for origin in (ALLOWED_ORIGIN, OTHER_ALLOWED_ORIGIN):
            resp = await client.post(MUTATE_PATH, headers={"Origin": origin, "X-CSRF-Token": csrf})
            assert resp.status_code == 200


async def test_logout_with_correct_token_clears_the_session(test_config: AppConfig) -> None:
    cookies, csrf = _session_cookies(test_config)

    async with _client(_make_app(test_config), cookies) as client:
        resp = await client.post(
            LOGOUT_PATH, headers={"Origin": ALLOWED_ORIGIN, "X-CSRF-Token": csrf}
        )

    assert resp.status_code == 204
    assert set(parse_set_cookies(resp.headers.get_list("set-cookie"))) == {
        SESSION_COOKIE,
        CSRF_COOKIE,
    }


def _bad_token_cases(config: AppConfig) -> dict[str, tuple[dict[str, str], dict[str, str]]]:
    """Map case id -> (cookies, extra headers) for a valid session with a bad CSRF token."""
    cookies, csrf = _session_cookies(config)
    other_cookies, other_csrf = _session_cookies(config)
    _, other_jti = create_session_token(uuid4(), config)
    signed_for_other_jti = new_csrf_token(other_jti, config)
    session_token, jti = create_session_token(uuid4(), config)
    return {
        "missing-header": (cookies, {}),
        "empty-header": (cookies, {"X-CSRF-Token": ""}),
        "header-differs-from-cookie": (cookies, {"X-CSRF-Token": other_csrf}),
        "unsigned-header": (cookies, {"X-CSRF-Token": "abc.def"}),
        # Header = cookie, but both were signed for another session's jti (a planted cookie).
        "signed-for-another-session": (
            {SESSION_COOKIE: cookies[SESSION_COOKIE], CSRF_COOKIE: signed_for_other_jti},
            {"X-CSRF-Token": signed_for_other_jti},
        ),
        "signed-for-another-users-session": (
            {SESSION_COOKIE: cookies[SESSION_COOKIE], CSRF_COOKIE: other_cookies[CSRF_COOKIE]},
            {"X-CSRF-Token": other_csrf},
        ),
        "no-csrf-cookie": ({SESSION_COOKIE: cookies[SESSION_COOKIE]}, {"X-CSRF-Token": csrf}),
        "garbage-cookie-and-header": (
            {SESSION_COOKIE: cookies[SESSION_COOKIE], CSRF_COOKIE: "x" * 300},
            {"X-CSRF-Token": "x" * 300},
        ),
        # Both signed for this session, but not the same token: only the double-submit compare
        # refuses it.
        "two-valid-tokens-that-differ": (
            {SESSION_COOKIE: session_token, CSRF_COOKIE: new_csrf_token(jti, config)},
            {"X-CSRF-Token": new_csrf_token(jti, config)},
        ),
    }


BAD_TOKEN_CASE_IDS = [
    "missing-header",
    "empty-header",
    "header-differs-from-cookie",
    "unsigned-header",
    "signed-for-another-session",
    "signed-for-another-users-session",
    "no-csrf-cookie",
    "garbage-cookie-and-header",
    "two-valid-tokens-that-differ",
]


def test_bad_token_case_ids_cover_every_case(test_config: AppConfig) -> None:
    assert list(_bad_token_cases(test_config)) == BAD_TOKEN_CASE_IDS


@pytest.mark.parametrize("case", BAD_TOKEN_CASE_IDS)
@pytest.mark.parametrize("path", [MUTATE_PATH, LOGOUT_PATH])
async def test_bad_token_with_a_valid_session_is_refused(
    test_config: AppConfig, case: str, path: str
) -> None:
    calls: list[str] = []
    cookies, headers = _bad_token_cases(test_config)[case]

    async with _client(_make_app(test_config, calls), cookies) as client:
        resp = await client.post(path, headers={"Origin": ALLOWED_ORIGIN, **headers})

    _assert_csrf_failed(resp)
    assert calls == []


async def test_header_must_be_the_cookie_token_even_if_both_are_signed_for_the_session(
    test_config: AppConfig, caplog: pytest.LogCaptureFixture
) -> None:
    session_token, jti = create_session_token(uuid4(), test_config)
    cookie_token, header_token = new_csrf_token(jti, test_config), new_csrf_token(jti, test_config)
    assert cookie_token != header_token
    assert verify_csrf_token(cookie_token, jti, test_config)
    assert verify_csrf_token(header_token, jti, test_config)
    cookies = {SESSION_COOKIE: session_token, CSRF_COOKIE: cookie_token}

    with caplog.at_level(logging.WARNING, logger="app.middleware.csrf"):
        async with _client(_make_app(test_config), cookies) as client:
            resp = await client.post(
                MUTATE_PATH, headers={"Origin": ALLOWED_ORIGIN, "X-CSRF-Token": header_token}
            )

    _assert_csrf_failed(resp)
    assert [r.__dict__["reason"] for r in caplog.records if r.name == "app.middleware.csrf"] == [
        "token_mismatch"
    ]


async def test_repeated_token_header_is_refused(test_config: AppConfig) -> None:
    cookies, csrf = _session_cookies(test_config)
    headers = [("Origin", ALLOWED_ORIGIN), ("X-CSRF-Token", csrf), ("X-CSRF-Token", csrf)]

    async with _client(_make_app(test_config), cookies) as client:
        resp = await client.post(MUTATE_PATH, headers=headers)

    _assert_csrf_failed(resp)


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
async def test_every_mutating_method_needs_the_token(test_config: AppConfig, method: str) -> None:
    cookies, _ = _session_cookies(test_config)

    async with _client(_make_app(test_config), cookies) as client:
        resp = await client.request(method, MUTATE_PATH, headers={"Origin": ALLOWED_ORIGIN})

    _assert_csrf_failed(resp)


async def test_unknown_methods_are_treated_as_mutations(test_config: AppConfig) -> None:
    async with _client(_make_app(test_config)) as client:
        resp = await client.request("PURGE", MUTATE_PATH)

    _assert_csrf_failed(resp)


# --- No valid session: the endpoint answers ---------------------------------------------------


@pytest.mark.parametrize(
    "cookies",
    [None, {SESSION_COOKIE: "garbage"}, {SESSION_COOKIE: "", CSRF_COOKIE: "a.b"}],
    ids=["no-cookie", "invalid-session", "empty-session"],
)
async def test_mutation_without_a_valid_session_gets_401_not_403(
    test_config: AppConfig, cookies: dict[str, str] | None
) -> None:
    async with _client(_make_app(test_config), cookies) as client:
        resp = await client.post(NEEDS_USER_PATH, headers={"Origin": ALLOWED_ORIGIN})

    assert resp.status_code == 401
    assert resp.json() == SESSION_ENDED


async def test_session_signed_with_another_secret_is_not_a_valid_session(
    test_config: AppConfig,
) -> None:
    other = make_test_config(JWT_SECRET=SecretStr("another-secret-that-is-at-least-32-chars-long"))
    cookies, csrf = _session_cookies(other)

    async with _client(_make_app(test_config), cookies) as client:
        resp = await client.post(
            NEEDS_USER_PATH, headers={"Origin": ALLOWED_ORIGIN, "X-CSRF-Token": csrf}
        )

    assert resp.status_code == 401
    assert resp.json() == SESSION_ENDED


async def test_logout_without_a_session_needs_no_token(test_config: AppConfig) -> None:
    async with _client(_make_app(test_config)) as client:
        resp = await client.post(LOGOUT_PATH, headers={"Origin": ALLOWED_ORIGIN})

    assert resp.status_code == 204


@pytest.mark.parametrize("path", [NEEDS_USER_PATH, LOGOUT_PATH])
async def test_origin_is_checked_even_without_a_session(test_config: AppConfig, path: str) -> None:
    calls: list[str] = []

    async with _client(_make_app(test_config, calls)) as client:
        disallowed = await client.post(path, headers={"Origin": EVIL_ORIGIN})
        missing = await client.post(path)

    _assert_csrf_failed(disallowed)
    _assert_csrf_failed(missing)
    assert calls == []


# --- Origin check ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": EVIL_ORIGIN},
        {"Origin": "null"},
        {"Origin": "null", "Referer": f"{ALLOWED_ORIGIN}/book"},
        {"Origin": ""},
        {"Origin": f"{ALLOWED_ORIGIN}/"},
        {"Origin": "http://localhost:5174"},
        {"Origin": "https://localhost:5173"},
        {"Origin": "HTTP://LOCALHOST:5173"},
        {"Origin": "http://localhost"},
        {"Origin": f"{ALLOWED_ORIGIN}, {EVIL_ORIGIN}"},
        {"Origin": EVIL_ORIGIN, "Referer": f"{ALLOWED_ORIGIN}/book"},
        {},
    ],
    ids=[
        "disallowed",
        "null",
        "null-with-allowed-referer",
        "empty",
        "trailing-slash",
        "other-port",
        "other-scheme",
        "uppercase",
        "no-port",
        "list",
        "disallowed-origin-allowed-referer",
        "neither-origin-nor-referer",
    ],
)
@pytest.mark.parametrize("path", [MUTATE_PATH, LOGOUT_PATH])
async def test_bad_origin_with_a_correct_token_is_refused(
    test_config: AppConfig, headers: dict[str, str], path: str
) -> None:
    calls: list[str] = []
    cookies, csrf = _session_cookies(test_config)

    async with _client(_make_app(test_config, calls), cookies) as client:
        resp = await client.post(path, headers={"X-CSRF-Token": csrf, **headers})

    _assert_csrf_failed(resp)
    assert calls == []


async def test_repeated_origin_header_is_refused(test_config: AppConfig) -> None:
    cookies, csrf = _session_cookies(test_config)
    headers = [("Origin", ALLOWED_ORIGIN), ("Origin", ALLOWED_ORIGIN), ("X-CSRF-Token", csrf)]

    async with _client(_make_app(test_config), cookies) as client:
        resp = await client.post(MUTATE_PATH, headers=headers)

    _assert_csrf_failed(resp)


@pytest.mark.parametrize(
    "referer",
    [f"{ALLOWED_ORIGIN}/book?sport=1&venue=2", ALLOWED_ORIGIN, f"{OTHER_ALLOWED_ORIGIN}/admin"],
)
@pytest.mark.parametrize("path", [MUTATE_PATH, LOGOUT_PATH])
async def test_no_origin_but_allowed_referer_passes(
    test_config: AppConfig, referer: str, path: str
) -> None:
    cookies, csrf = _session_cookies(test_config)

    async with _client(_make_app(test_config), cookies) as client:
        resp = await client.post(path, headers={"Referer": referer, "X-CSRF-Token": csrf})

    assert resp.status_code in {200, 204}


@pytest.mark.parametrize(
    "referer",
    [
        f"{EVIL_ORIGIN}/page",
        "http://localhost:5173.evil.example/",
        "http://user:pass@localhost:5173/",
        "http://localhost:99999/",
        "http://localhost:0/",
        "ftp://localhost:5173/",
        "//localhost:5173/book",
        "/book",
        "null",
        "",
    ],
)
async def test_disallowed_or_unusable_referer_is_refused(
    test_config: AppConfig, referer: str
) -> None:
    cookies, csrf = _session_cookies(test_config)

    async with _client(_make_app(test_config), cookies) as client:
        resp = await client.post(MUTATE_PATH, headers={"Referer": referer, "X-CSRF-Token": csrf})

    _assert_csrf_failed(resp)


async def test_middleware_fails_closed_if_cors_origins_were_empty(test_config: AppConfig) -> None:
    # AppConfig refuses an empty CORS_ORIGINS at startup (test_config.py); model_copy skips that
    # validation to show the middleware itself would still refuse every mutation.
    config = test_config.model_copy(update={"CORS_ORIGINS": []})
    cookies, csrf = _session_cookies(config)

    async with _client(_make_app(config), cookies) as client:
        resp = await client.post(
            MUTATE_PATH, headers={"Origin": ALLOWED_ORIGIN, "X-CSRF-Token": csrf}
        )

    _assert_csrf_failed(resp)


@pytest.mark.parametrize(
    ("raw_headers", "expected"),
    [
        ([("origin", ALLOWED_ORIGIN)], ALLOWED_ORIGIN),
        ([("origin", "null")], None),
        ([("origin", "a"), ("origin", "b")], None),
        ([("referer", "http://LocalHost:5173/x?y=1#z")], ALLOWED_ORIGIN),
        ([("referer", "https://[::1]:8443/a")], "https://[::1]:8443"),
        ([("referer", "http://localhost:5173/a"), ("referer", "http://localhost:5173/b")], None),
        ([("referer", "http://localhost:abc/")], None),
        ([], None),
    ],
)
def test_request_origin(raw_headers: list[tuple[str, str]], expected: str | None) -> None:
    headers = Headers(raw=[(k.encode(), v.encode()) for k, v in raw_headers])

    assert request_origin(headers) == expected


# --- POST /auth/google: no token, but the Origin check -----------------------------------------


def test_token_exempt_list_is_exactly_sign_in() -> None:
    # Adding a route here weakens CSRF protection: update this test and auth.md together.
    assert frozenset({("POST", "/api/v1/auth/google")}) == TOKEN_EXEMPT_ROUTES


@pytest.mark.parametrize("with_stale_session", [False, True])
async def test_google_sign_in_needs_no_token(
    test_config: AppConfig, with_stale_session: bool
) -> None:
    # A signed-in user may sign in again (account switch) without sending the token.
    cookies = _session_cookies(test_config)[0] if with_stale_session else None

    async with _client(_make_app(test_config), cookies) as client:
        resp = await client.post(GOOGLE_PATH, headers={"Origin": ALLOWED_ORIGIN})

    assert resp.status_code == 200
    assert resp.json() == {"signed_in": True}


@pytest.mark.parametrize(
    "headers",
    [{"Origin": EVIL_ORIGIN}, {"Origin": "null"}, {"Referer": f"{EVIL_ORIGIN}/"}, {}],
    ids=["disallowed", "null", "disallowed-referer", "neither"],
)
async def test_google_sign_in_is_refused_from_a_bad_origin(
    test_config: AppConfig, headers: dict[str, str]
) -> None:
    calls: list[str] = []

    async with _client(_make_app(test_config, calls)) as client:
        resp = await client.post(GOOGLE_PATH, headers=headers)

    _assert_csrf_failed(resp)
    assert calls == []


@pytest.mark.parametrize("path", [f"{GOOGLE_PATH}/", "/api/v1/auth/GOOGLE", "/api/v1/auth/g"])
async def test_token_exemption_matches_the_exact_path_only(
    test_config: AppConfig, path: str
) -> None:
    cookies, _ = _session_cookies(test_config)

    async with _client(_make_app(test_config), cookies) as client:
        resp = await client.post(path, headers={"Origin": ALLOWED_ORIGIN})

    _assert_csrf_failed(resp)


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
async def test_token_exemption_is_for_post_only(test_config: AppConfig, method: str) -> None:
    # No route is needed: the CSRF check runs before routing, so a path-only exemption would let
    # these through to a 405 instead.
    cookies, _ = _session_cookies(test_config)

    async with _client(_make_app(test_config), cookies) as client:
        resp = await client.request(method, GOOGLE_PATH, headers={"Origin": ALLOWED_ORIGIN})

    _assert_csrf_failed(resp)


# --- Multipart --------------------------------------------------------------------------------


async def test_multipart_post_is_checked_and_reaches_the_endpoint_intact(
    test_config: AppConfig,
) -> None:
    calls: list[str] = []
    cookies, csrf = _session_cookies(test_config)
    files = {"front_image": ("front.webp", b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 64)}
    data = {"program_id": "1", "admission_year": "2025", "consent": "true"}

    async with _client(_make_app(test_config, calls), cookies) as client:
        no_token = await client.post(
            UPLOAD_PATH, headers={"Origin": ALLOWED_ORIGIN}, files=files, data=data
        )
        bad_origin = await client.post(
            UPLOAD_PATH,
            headers={"Origin": EVIL_ORIGIN, "X-CSRF-Token": csrf},
            files=files,
            data=data,
        )
        assert calls == []
        ok = await client.post(
            UPLOAD_PATH,
            headers={"Origin": ALLOWED_ORIGIN, "X-CSRF-Token": csrf},
            files=files,
            data=data,
        )

    _assert_csrf_failed(no_token)
    _assert_csrf_failed(bad_origin)
    assert ok.status_code == 200
    assert ok.json() == {"size": int(ok.request.headers["content-length"]), "has_file": True}
    assert calls == ["upload"]


# --- Response, CORS, order and logging ----------------------------------------------------------


async def test_403_keeps_request_id_and_gets_cors_headers_for_an_allowed_origin(
    test_config: AppConfig,
) -> None:
    cookies, _ = _session_cookies(test_config)
    request_id = "csrf-test-request-0001"

    async with _client(_make_app(test_config), cookies) as client:
        resp = await client.post(
            MUTATE_PATH, headers={"Origin": ALLOWED_ORIGIN, "X-Request-ID": request_id}
        )

    _assert_csrf_failed(resp)
    assert resp.headers["content-type"] == "application/json"
    assert resp.headers["x-request-id"] == request_id
    assert resp.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert resp.headers["access-control-allow-credentials"] == "true"
    assert "X-Request-ID" in resp.headers["access-control-expose-headers"]


async def test_403_for_a_disallowed_origin_has_no_cors_headers(test_config: AppConfig) -> None:
    async with _client(_make_app(test_config)) as client:
        resp = await client.post(MUTATE_PATH, headers={"Origin": EVIL_ORIGIN})

    _assert_csrf_failed(resp)
    assert "access-control-allow-origin" not in resp.headers
    assert "x-request-id" in resp.headers


async def test_preflight_never_reaches_the_csrf_check(test_config: AppConfig) -> None:
    calls: list[str] = []
    cookies, _ = _session_cookies(test_config)

    async with _client(_make_app(test_config, calls), cookies) as client:
        # A valid session and no token: a real POST would be refused, the preflight is not.
        resp = await client.options(
            MUTATE_PATH,
            headers={
                "Origin": ALLOWED_ORIGIN,
                "Access-Control-Request-Method": "DELETE",
                "Access-Control-Request-Headers": "Content-Type, X-CSRF-Token",
            },
        )

    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert resp.headers["access-control-max-age"] == "600"
    assert calls == []


def test_middleware_order(test_config: AppConfig) -> None:
    app = create_app(test_config)

    # Outermost first; the security headers middleware (#31) will go between access log and CORS.
    # The unhandled-exception catch (#120) sits inside CORS and outside CSRF.
    classes: list[object] = [m.cls for m in app.user_middleware]
    assert classes == [
        RequestIdMiddleware,
        AccessLogMiddleware,
        CORSMiddleware,
        UnhandledExceptionMiddleware,
        CsrfMiddleware,
    ]


async def test_failure_is_logged_with_a_reason_and_no_secrets(
    test_config: AppConfig, caplog: pytest.LogCaptureFixture
) -> None:
    cookies, csrf = _session_cookies(test_config)
    _, other_csrf = _session_cookies(test_config)

    with caplog.at_level(logging.INFO):
        async with _client(_make_app(test_config), cookies) as client:
            resp = await client.post(
                f"{MUTATE_PATH}?q=student@ahduni.edu.in",
                headers={"Origin": ALLOWED_ORIGIN, "X-CSRF-Token": other_csrf},
            )

    _assert_csrf_failed(resp)
    [failure] = [r for r in caplog.records if r.name == "app.middleware.csrf"]
    assert failure.levelno == logging.WARNING
    assert failure.__dict__["reason"] == "token_mismatch"
    assert failure.__dict__["method"] == "POST"
    [access] = [r for r in caplog.records if r.name == "app.access"]
    assert access.__dict__["status"] == 403
    # The app's own lines only (httpx, the test client, logs the URL it requested).
    logged = " ".join(str(r.__dict__) for r in caplog.records if r.name.startswith("app."))
    for secret in (csrf, other_csrf, cookies[SESSION_COOKIE], "student@ahduni.edu.in"):
        assert secret not in logged


@pytest.mark.parametrize(
    ("headers", "reason"),
    [
        ({}, "no_origin"),
        ({"Origin": EVIL_ORIGIN}, "origin_not_allowed"),
        ({"Origin": ALLOWED_ORIGIN}, "token_missing"),
    ],
)
async def test_failure_reasons(
    test_config: AppConfig,
    caplog: pytest.LogCaptureFixture,
    headers: dict[str, str],
    reason: str,
) -> None:
    cookies, _ = _session_cookies(test_config)

    with caplog.at_level(logging.WARNING, logger="app.middleware.csrf"):
        async with _client(_make_app(test_config), cookies) as client:
            await client.post(MUTATE_PATH, headers=headers)

    [failure] = [r for r in caplog.records if r.name == "app.middleware.csrf"]
    assert failure.__dict__["reason"] == reason
    # Only a refused origin is logged; token failures log no header values at all.
    assert ("origin" in failure.__dict__) is (reason == "origin_not_allowed")


LONG_ORIGIN = "https://" + "a" * 300 + ".example"


@pytest.mark.parametrize(
    ("headers", "logged_origin"),
    [
        ({"Origin": EVIL_ORIGIN}, EVIL_ORIGIN),
        ({"Origin": "http://localhost:5174"}, "http://localhost:5174"),
        (
            {"Referer": "https://Evil.Example:8443/page?q=student@ahduni.edu.in"},
            "https://evil.example:8443",
        ),
        ({"Origin": LONG_ORIGIN}, LONG_ORIGIN[:100]),
        ({"Origin": "https://student@ahduni.edu.in"}, "(malformed)"),
        ({"Origin": "student@ahduni.edu.in"}, "(malformed)"),
        ({"Origin": "https://evil.example/?email=student@ahduni.edu.in"}, "(malformed)"),
    ],
    ids=[
        "disallowed",
        "other-port",
        "referer-origin-only",
        "truncated",
        "userinfo",
        "not-an-origin",
        "path-and-query",
    ],
)
async def test_refused_origin_is_logged_in_a_safe_shape(
    test_config: AppConfig,
    caplog: pytest.LogCaptureFixture,
    headers: dict[str, str],
    logged_origin: str,
) -> None:
    with caplog.at_level(logging.WARNING, logger="app.middleware.csrf"):
        async with _client(_make_app(test_config)) as client:
            resp = await client.post(MUTATE_PATH, headers=headers)

    _assert_csrf_failed(resp)
    [failure] = [r for r in caplog.records if r.name == "app.middleware.csrf"]
    assert failure.__dict__["reason"] == "origin_not_allowed"
    assert failure.__dict__["origin"] == logged_origin
    assert "student@ahduni.edu.in" not in str(failure.__dict__)


@pytest.mark.parametrize(
    ("origin", "expected"),
    [
        ("https://sports.ahduni.edu.in", "https://sports.ahduni.edu.in"),
        ("http://localhost:5173", "http://localhost:5173"),
        ("http://[::1]:5173", "http://[::1]:5173"),
        ("chrome-extension://abcdef", "chrome-extension://abcdef"),
        ("null", "(malformed)"),
        ("", "(malformed)"),
        ("https://evil.example:123456", "(malformed)"),
        ("https://a@b.example", "(malformed)"),
        ("https://evil.example\nINFO fake line", "(malformed)"),
    ],
)
def test_loggable_origin(origin: str, expected: str) -> None:
    assert loggable_origin(origin) == expected
