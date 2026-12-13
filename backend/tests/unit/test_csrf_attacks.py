"""Adversarial requests against the CSRF middleware, sent as raw ASGI where httpx would refuse.

Each test pins a defence that holds: method case, malformed and oversized ``Origin`` / ``Referer``
values, raw bytes in headers and cookies, cookies split over two ``Cookie`` headers, planted
``csrf_token`` cookies and method-override headers. Nothing here may answer ``500``.
"""

import json
import logging
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from starlette.types import Message

from app.auth.session import CSRF_COOKIE, SESSION_COOKIE, create_session_token, new_csrf_token
from app.core.config import AppConfig
from tests.unit.test_csrf import (
    ALLOWED_ORIGIN,
    CSRF_FAILED,
    MUTATE_PATH,
    NEEDS_USER_PATH,
    SESSION_ENDED,
    _make_app,
    _session_cookies,
)

RawHeaders = list[tuple[bytes, bytes]]


async def _send(
    app: FastAPI, method: str, path: str, headers: RawHeaders
) -> tuple[int, dict[str, Any] | None, RawHeaders]:
    """Call ``app`` with exactly these header bytes; return status, JSON body and headers."""
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"testserver"), *headers],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }
    messages: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        messages.append(message)

    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], json.loads(body) if body else None, list(start["headers"])


def _cookie_header(cookies: dict[str, str]) -> tuple[bytes, bytes]:
    return b"cookie", "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()


def _signed_in(config: AppConfig) -> tuple[RawHeaders, str]:
    """Headers of a signed-in request from the allowed origin, and its correct token."""
    cookies, csrf = _session_cookies(config)
    return [(b"origin", ALLOWED_ORIGIN.encode()), _cookie_header(cookies)], csrf


# --- Method names -----------------------------------------------------------------------------


@pytest.mark.parametrize("method", ["post", "Post", "delete", "pAtCh", "PROPFIND", "TRACE"])
async def test_a_mutating_method_in_any_case_is_still_checked(
    test_config: AppConfig, method: str
) -> None:
    calls: list[str] = []
    headers, _ = _signed_in(test_config)

    status, body, _ = await _send(_make_app(test_config, calls), method, MUTATE_PATH, headers)

    assert (status, body) == (403, CSRF_FAILED)
    assert calls == []


@pytest.mark.parametrize("method", ["get", "head", "options"])
async def test_only_the_exact_safe_method_names_skip_the_check(
    test_config: AppConfig, method: str
) -> None:
    # Deny by default: a lower-case "get" is not GET, so it is checked like any mutation.
    status, body, _ = await _send(_make_app(test_config), method, MUTATE_PATH, [])

    assert (status, body) == (403, CSRF_FAILED)


async def test_a_method_override_header_does_not_turn_a_post_into_a_get(
    test_config: AppConfig,
) -> None:
    calls: list[str] = []
    headers = [(b"x-http-method-override", b"GET"), (b"x-method-override", b"GET")]

    status, body, _ = await _send(_make_app(test_config, calls), "POST", MUTATE_PATH, headers)

    assert (status, body) == (403, CSRF_FAILED)
    assert calls == []


async def test_head_on_a_mutating_route_never_runs_the_handler(test_config: AppConfig) -> None:
    calls: list[str] = []
    app = _make_app(test_config, calls)

    @app.post("/api/v1/_test/post-only")
    async def _post_only() -> None:
        calls.append("post-only")

    status, _, _ = await _send(app, "HEAD", "/api/v1/_test/post-only", [])

    assert status == 405
    assert calls == []


# --- Origin values ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_origin",
    [
        b" " + ALLOWED_ORIGIN.encode(),
        ALLOWED_ORIGIN.encode() + b" ",
        ALLOWED_ORIGIN.encode() + b"\t",
        ALLOWED_ORIGIN.encode() + b"\x00",
        ALLOWED_ORIGIN.encode() + b"\xff",
        "http://lоcalhost:5173".encode(),  # noqa: RUF001 - a Cyrillic o on purpose
        b"http://localhost:05173",
        b"http://localhost:5173.",
        b"http://127.0.0.1:5173",
        b"http://[::1]:5173",
        b"http://localhost.:5173",
        ALLOWED_ORIGIN.encode() * 2,
        ALLOWED_ORIGIN.encode() + b"," + ALLOWED_ORIGIN.encode(),
        b"*",
        b"x" * 16_384,
    ],
    ids=[
        "leading-space",
        "trailing-space",
        "trailing-tab",
        "null-byte",
        "latin-1-byte",
        "homoglyph",
        "zero-padded-port",
        "port-dot",
        "loopback-ip",
        "ipv6-loopback",
        "trailing-dot-host",
        "doubled",
        "comma-list-of-allowed",
        "wildcard",
        "oversized",
    ],
)
async def test_an_origin_that_is_not_exactly_allowed_is_refused_even_with_a_correct_token(
    test_config: AppConfig, caplog: pytest.LogCaptureFixture, raw_origin: bytes
) -> None:
    calls: list[str] = []
    cookies, csrf = _session_cookies(test_config)
    headers = [
        (b"origin", raw_origin),
        _cookie_header(cookies),
        (b"x-csrf-token", csrf.encode()),
    ]

    with caplog.at_level(logging.WARNING, logger="app.middleware.csrf"):
        status, body, _ = await _send(_make_app(test_config, calls), "POST", MUTATE_PATH, headers)

    assert (status, body) == (403, CSRF_FAILED)
    assert calls == []
    [failure] = [r for r in caplog.records if r.name == "app.middleware.csrf"]
    logged = failure.__dict__.get("origin", "")
    assert len(logged) <= 100
    assert "\x00" not in logged
    assert "\t" not in logged


@pytest.mark.parametrize(
    "raw_referer",
    [
        b"http://localhost:5173\\@evil.example/",
        b"http://evil.example\\@localhost:5173/",
        b"http://evil.example#@localhost:5173/",
        b"http://evil.example?@localhost:5173/",
        b"http://localhost:5173:5173/",
        b"http://localhost:+5173/",
        b"http://localhost:5173%2F@evil.example/",
        b"http://%6cocalhost:5173/",
        "http://lоcalhost:5173/".encode(),  # noqa: RUF001 - a Cyrillic o on purpose
        b"http://localhost:5173\xff/",
        b"javascript://localhost:5173/%0aalert(1)",
        b"data:text/html,http://localhost:5173/",
        b"http:///localhost:5173/",
        b"http://" + b"a" * 16_384 + b"/",
    ],
    ids=[
        "backslash-userinfo",
        "backslash-host-confusion",
        "fragment-userinfo",
        "query-userinfo",
        "double-port",
        "signed-port",
        "encoded-slash-userinfo",
        "percent-encoded-host",
        "homoglyph",
        "latin-1-byte",
        "javascript-scheme",
        "data-url",
        "empty-host",
        "oversized-host",
    ],
)
async def test_a_referer_that_does_not_name_an_allowed_origin_is_refused(
    test_config: AppConfig, raw_referer: bytes
) -> None:
    calls: list[str] = []
    cookies, csrf = _session_cookies(test_config)
    headers = [
        (b"referer", raw_referer),
        _cookie_header(cookies),
        (b"x-csrf-token", csrf.encode()),
    ]

    status, body, _ = await _send(_make_app(test_config, calls), "POST", MUTATE_PATH, headers)

    assert (status, body) == (403, CSRF_FAILED)
    assert calls == []


async def test_an_empty_origin_does_not_fall_back_to_an_allowed_referer(
    test_config: AppConfig,
) -> None:
    cookies, csrf = _session_cookies(test_config)
    headers = [
        (b"origin", b""),
        (b"referer", f"{ALLOWED_ORIGIN}/book".encode()),
        _cookie_header(cookies),
        (b"x-csrf-token", csrf.encode()),
    ]

    status, body, _ = await _send(_make_app(test_config), "POST", MUTATE_PATH, headers)

    assert (status, body) == (403, CSRF_FAILED)


# --- Token and cookie values -----------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_token",
    [b"\xe9" * 40, b"\x00", b"a.b\x00c", b"." * 50, b"x" * 65_536, b"\xc3\xa9.\xc3\xa9"],
    ids=["latin-1", "null-byte", "embedded-null", "dots-only", "oversized", "utf-8-bytes"],
)
async def test_odd_token_bytes_in_header_and_cookie_are_refused_without_a_500(
    test_config: AppConfig, raw_token: bytes
) -> None:
    calls: list[str] = []
    session_token, _ = create_session_token(uuid4(), test_config)
    headers = [
        (b"origin", ALLOWED_ORIGIN.encode()),
        (
            b"cookie",
            f"{SESSION_COOKIE}={session_token}; ".encode()
            + CSRF_COOKIE.encode()
            + b"="
            + raw_token,
        ),
        (b"x-csrf-token", raw_token),
    ]

    status, body, _ = await _send(_make_app(test_config, calls), "POST", MUTATE_PATH, headers)

    assert (status, body) == (403, CSRF_FAILED)
    assert calls == []


@pytest.mark.parametrize(
    "raw_cookie",
    [
        b"au_session=\xff\xfe; csrf_token=\x00",
        b"au_session; csrf_token",
        b"=; ==; ;;;",
        b'au_session="unterminated',
        b"au_session=" + b"e" * 65_536,
        b"au_session=eyJhbGciOiJub25lIn0.eyJzdWIiOiJ4In0.",
    ],
    ids=["binary", "no-values", "empty-names", "unterminated-quote", "oversized", "alg-none-jwt"],
)
async def test_a_garbage_cookie_header_is_no_session_and_never_a_500(
    test_config: AppConfig, raw_cookie: bytes
) -> None:
    app = _make_app(test_config)
    origin = (b"origin", ALLOWED_ORIGIN.encode())

    # No valid session: the token check is skipped, and an endpoint needing a user answers 401.
    status, body, _ = await _send(app, "POST", NEEDS_USER_PATH, [origin, (b"cookie", raw_cookie)])

    assert (status, body) == (401, SESSION_ENDED)


async def test_lower_case_token_header_name_is_accepted(test_config: AppConfig) -> None:
    # HTTP/2 sends header names in lower case; ASGI always does.
    headers, csrf = _signed_in(test_config)
    headers.append((b"x-csrf-token", csrf.encode()))

    status, _, _ = await _send(_make_app(test_config), "POST", MUTATE_PATH, headers)

    assert status == 200


async def test_a_token_in_the_query_string_or_a_form_field_name_does_not_count(
    test_config: AppConfig,
) -> None:
    headers, csrf = _signed_in(test_config)
    headers.append((b"csrf-token", csrf.encode()))  # not the header the middleware reads

    status, body, _ = await _send(
        _make_app(test_config), "POST", f"{MUTATE_PATH}?csrf_token={csrf}", headers
    )

    assert (status, body) == (403, CSRF_FAILED)


async def test_a_session_in_a_second_cookie_header_is_still_token_checked(
    test_config: AppConfig,
) -> None:
    # The session cookie is hidden in a second Cookie header: the middleware still finds it (as
    # get_current_user does), so the request cannot skip the token check and act as the user.
    calls: list[str] = []
    cookies, _ = _session_cookies(test_config)
    headers = [
        (b"origin", ALLOWED_ORIGIN.encode()),
        (b"cookie", b"theme=dark"),
        _cookie_header(cookies),
    ]

    status, body, _ = await _send(_make_app(test_config, calls), "POST", NEEDS_USER_PATH, headers)

    assert (status, body) == (403, CSRF_FAILED)
    assert calls == []


@pytest.mark.parametrize("planted_first", [True, False])
async def test_a_planted_csrf_cookie_never_replaces_the_real_token(
    test_config: AppConfig, planted_first: bool
) -> None:
    # A sibling site plants its own csrf_token (signed for its own session) for the parent
    # domain and sends the same value as the header; the victim's real cookie is also sent.
    calls: list[str] = []
    victim_cookies, real_csrf = _session_cookies(test_config)
    _, attacker_jti = create_session_token(uuid4(), test_config)
    planted = new_csrf_token(attacker_jti, test_config)
    pairs = [f"{CSRF_COOKIE}={planted}", f"{CSRF_COOKIE}={real_csrf}"]
    if not planted_first:
        pairs.reverse()
    cookie = f"{SESSION_COOKIE}={victim_cookies[SESSION_COOKIE]}; " + "; ".join(pairs)
    headers = [
        (b"origin", ALLOWED_ORIGIN.encode()),
        (b"cookie", cookie.encode()),
        (b"x-csrf-token", planted.encode()),
    ]

    status, body, _ = await _send(_make_app(test_config, calls), "POST", MUTATE_PATH, headers)

    assert (status, body) == (403, CSRF_FAILED)
    assert calls == []


async def test_every_refusal_still_carries_exactly_one_request_id(test_config: AppConfig) -> None:
    status, _, headers = await _send(
        _make_app(test_config),
        "POST",
        MUTATE_PATH,
        [(b"x-request-id", b"attacker-chosen-id-1"), (b"x-request-id", b"second-id-000002")],
    )

    assert status == 403
    request_ids = [v for k, v in headers if k.lower() == b"x-request-id"]
    assert request_ids == [b"attacker-chosen-id-1"]
