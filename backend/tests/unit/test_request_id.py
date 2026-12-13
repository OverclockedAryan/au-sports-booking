"""Unit tests for pure ASGI RequestIdMiddleware."""

import asyncio
import re

import httpx
import pytest
from fastapi import Response
from starlette.types import Message, Receive, Scope, Send

from app.core.config import AppConfig
from app.core.request_id import RequestIdMiddleware, get_request_id, resolve_request_id
from app.main import create_app

_UUID4_HEX_RE = re.compile(r"^[0-9a-f]{32}$")


@pytest.mark.parametrize("bad_id", ["bad\r\ninjection-1234", "valid-looking-id\n", None])
def test_resolve_request_id_rejects_control_characters_and_missing(bad_id: str | None) -> None:
    # httpx refuses to send CR/LF in headers, so header-injection values are checked directly.
    generated = resolve_request_id(bad_id)
    assert generated != bad_id
    assert _UUID4_HEX_RE.fullmatch(generated)


async def test_generated_request_id_on_success_without_incoming_header(
    test_config: AppConfig,
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/_test/ok")
    async def _ok() -> dict[str, bool]:
        return {"ok": True}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        first = await client.get("/api/v1/_test/ok")
        second = await client.get("/api/v1/_test/ok")

    assert first.status_code == 200
    assert _UUID4_HEX_RE.fullmatch(first.headers["X-Request-ID"])
    assert first.headers["X-Request-ID"] != second.headers["X-Request-ID"]


async def test_valid_incoming_request_id_is_echoed_and_available_in_context(
    test_config: AppConfig,
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/_test/rid")
    async def _rid() -> dict[str, str | None]:
        return {"rid": get_request_id()}

    valid_id = "nginx-req_01.abcdef"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/v1/_test/rid", headers={"X-Request-ID": valid_id})

    assert resp.status_code == 200
    assert resp.headers.get("X-Request-ID") == valid_id
    assert resp.json() == {"rid": valid_id}
    assert get_request_id() is None


@pytest.mark.parametrize(
    "bad_id",
    [
        "../../etc",
        "short",
        "a" * 200,
        "has space 12345",
        "a" * 65,
        "",
    ],
)
async def test_invalid_incoming_request_id_is_replaced(
    bad_id: str,
    test_config: AppConfig,
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/_test/ping")
    async def _ping() -> dict[str, bool]:
        return {"ok": True}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/v1/_test/ping", headers={"X-Request-ID": bad_id})

    assert resp.status_code == 200
    returned = resp.headers.get("X-Request-ID")
    assert returned is not None
    assert returned != bad_id
    assert _UUID4_HEX_RE.fullmatch(returned)


# --- Attacks: boundaries, odd bytes, duplicates and isolation ---------------------------------


@pytest.mark.parametrize(
    ("incoming", "reused"),
    [
        ("a" * 8, True),
        ("a" * 64, True),
        ("A.b_C-9.", True),
        ("a" * 7, False),
        ("é" * 10, False),  # non-ASCII letters do not match [A-Za-z]
        ("１２３４５６７８９", False),  # fullwidth digits  # noqa: RUF001
        ("abcdefgh\x00", False),
        ("abcdefgh\t", False),
        ("abcd/efgh", False),
        ("abcd%0d%0aX-Evil:1", False),
        ("abcdefgh\n", False),  # `$` alone would match before a final newline; fullmatch does not
    ],
)
def test_resolve_request_id_boundaries(incoming: str, reused: bool) -> None:
    assert (resolve_request_id(incoming) == incoming) is reused


async def test_first_of_duplicate_request_id_headers_wins_and_is_echoed_once(
    test_config: AppConfig,
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/_test/dup")
    async def _dup() -> dict[str, str | None]:
        return {"rid": get_request_id()}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp = await client.get(
            "/api/v1/_test/dup",
            headers=[("X-Request-ID", "first-id-0001"), ("X-Request-ID", "second-id-0002")],
        )

    assert resp.json() == {"rid": "first-id-0001"}
    assert resp.headers.get_list("X-Request-ID") == ["first-id-0001"]


async def test_a_handler_cannot_replace_or_duplicate_the_request_id_header(
    test_config: AppConfig,
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/_test/spoof")
    async def _spoof() -> Response:
        return Response(headers={"X-Request-ID": "handler-chosen-id"})

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp = await client.get("/api/v1/_test/spoof", headers={"X-Request-ID": "client-id-0001"})

    assert resp.headers.get_list("X-Request-ID") == ["client-id-0001"]


async def test_concurrent_requests_never_see_each_others_request_id(
    test_config: AppConfig,
) -> None:
    app = create_app(test_config)
    both_inside = asyncio.Barrier(2)

    @app.get("/api/v1/_test/slow")
    async def _slow() -> dict[str, str | None]:
        before = get_request_id()
        await both_inside.wait()  # the other request has set its own ID by now
        return {"before": before, "after": get_request_id()}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        first, second = await asyncio.wait_for(
            asyncio.gather(
                client.get("/api/v1/_test/slow", headers={"X-Request-ID": "request-one-0001"}),
                client.get("/api/v1/_test/slow", headers={"X-Request-ID": "request-two-0002"}),
            ),
            timeout=10,
        )

    assert first.json() == {"before": "request-one-0001", "after": "request-one-0001"}
    assert second.json() == {"before": "request-two-0002", "after": "request-two-0002"}
    assert get_request_id() is None


async def test_non_http_scopes_pass_through_untouched() -> None:
    seen: list[str | None] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append(get_request_id())

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(message: Message) -> None:
        return None

    scope: Scope = {"type": "lifespan"}
    await RequestIdMiddleware(inner)(scope, receive, send)

    assert seen == [None]
    assert "state" not in scope
