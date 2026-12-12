"""Unit tests for the standardized error envelope, exception handlers, and doc sync."""

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import BackgroundTasks, FastAPI
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import AppConfig
from app.core.errors import ERROR_STATUS, ApiError, ErrorCode, build_error_payload
from app.main import create_app


class _SamplePayload(BaseModel):
    email: str
    spots: int


class _RecordSpyHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.NOTSET)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@asynccontextmanager
async def _attach_uvicorn_error_spy() -> AsyncIterator[_RecordSpyHandler]:
    spy = _RecordSpyHandler()
    uv_error_logger = logging.getLogger("uvicorn.error")
    uv_error_logger.addHandler(spy)
    try:
        yield spy
    finally:
        uv_error_logger.removeHandler(spy)


@asynccontextmanager
async def _run_uvicorn_server(app: ASGIApp) -> AsyncIterator[str]:
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=0,
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)
    serve_task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            if serve_task.done():
                await serve_task
            await asyncio.sleep(0.01)
        port = int(server.servers[0].sockets[0].getsockname()[1])
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await serve_task


def _build_test_app(test_config: AppConfig) -> FastAPI:
    app = create_app(test_config)

    @app.get("/api/v1/_test/ok")
    async def _ok() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/v1/_test/slot-full")
    async def _slot_full() -> None:
        raise ApiError(409, ErrorCode.SLOT_FULL, "Sorry, that spot just went.")

    @app.get("/api/v1/_test/with-details")
    async def _with_details() -> None:
        raise ApiError(
            400,
            ErrorCode.INVALID_WINDOW,
            "Outside booking window.",
            details={"reason": "closed"},
        )

    @app.post("/api/v1/_test/validate")
    async def _validate(payload: _SamplePayload) -> dict[str, object]:
        return {"ok": True, "spots": payload.spots}

    @app.get("/api/v1/_test/api-503")
    async def _api_503() -> None:
        raise ApiError(503, ErrorCode.SERVICE_UNAVAILABLE, "Maintenance window.")

    @app.get("/api/v1/_test/boom")
    async def _boom() -> None:
        raise RuntimeError("secret-internal-db-failure")

    @app.get("/api/v1/_test/boom-background")
    async def _boom_background(background_tasks: BackgroundTasks) -> dict[str, bool]:
        def _fail_in_bg() -> None:
            raise RuntimeError("background-job-failure")

        background_tasks.add_task(_fail_in_bg)
        return {"ok": True}

    @app.get("/api/v1/_test/boom-stream")
    async def _boom_stream() -> StreamingResponse:
        async def _chunks() -> AsyncIterator[bytes]:
            yield b"partial-"
            raise RuntimeError("mid-stream-failure")

        return StreamingResponse(_chunks(), media_type="text/plain")

    return app


def _uvicorn_error_logs(
    entries: list[dict[str, object]],
    uv_spy: _RecordSpyHandler,
) -> tuple[list[dict[str, object]], list[logging.LogRecord]]:
    json_errors = [
        entry
        for entry in entries
        if entry.get("logger") == "uvicorn.error" and entry.get("level") == "ERROR"
    ]
    spy_errors = [rec for rec in uv_spy.records if rec.levelno >= logging.ERROR]
    return json_errors, spy_errors


def test_build_error_payload_formats_optional_fields() -> None:
    assert build_error_payload(ErrorCode.NOT_FOUND) == {
        "error_code": "NOT_FOUND",
        "message": "We couldn't find that.",
    }
    assert build_error_payload(
        ErrorCode.VALIDATION_ERROR,
        "Invalid fields.",
        details={"errors": [{"loc": ["body"], "msg": "bad", "type": "value_error"}]},
        request_id="req-helper-1234",
    ) == {
        "error_code": "VALIDATION_ERROR",
        "message": "Invalid fields.",
        "details": {"errors": [{"loc": ["body"], "msg": "bad", "type": "value_error"}]},
        "request_id": "req-helper-1234",
    }


async def test_api_error_returns_exact_envelope_without_details(test_config: AppConfig) -> None:
    app = _build_test_app(test_config)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/v1/_test/slot-full")

    assert resp.status_code == 409
    assert resp.json() == {
        "error_code": "SLOT_FULL",
        "message": "Sorry, that spot just went.",
    }
    assert "X-Request-ID" in resp.headers


async def test_api_error_includes_details_when_provided(test_config: AppConfig) -> None:
    app = _build_test_app(test_config)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/v1/_test/with-details")

    assert resp.status_code == 400
    assert resp.json() == {
        "error_code": "INVALID_WINDOW",
        "message": "Outside booking window.",
        "details": {"reason": "closed"},
    }


async def test_validation_error_drops_input_and_ctx(test_config: AppConfig) -> None:
    app = _build_test_app(test_config)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.post(
            "/api/v1/_test/validate",
            json={"email": "student@ahduni.edu.in", "spots": "not-a-number"},
            headers={"Origin": test_config.CORS_ORIGINS[0]},
        )

    assert resp.status_code == 422
    body = resp.json()
    assert body["error_code"] == "VALIDATION_ERROR"
    assert body["message"] == "Some details are not valid."
    errors = body["details"]["errors"]
    assert len(errors) >= 1
    for err in errors:
        assert set(err.keys()) == {"loc", "msg", "type"}
        assert "input" not in err
        assert "ctx" not in err
    assert "not-a-number" not in resp.text
    assert "student@ahduni.edu.in" not in resp.text


async def test_unknown_path_returns_404_not_found(test_config: AppConfig) -> None:
    app = _build_test_app(test_config)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/v1/does-not-exist")

    assert resp.status_code == 404
    body = resp.json()
    assert body["error_code"] == "NOT_FOUND"
    assert isinstance(body["message"], str) and body["message"]
    assert "X-Request-ID" in resp.headers


async def test_wrong_method_returns_405_method_not_allowed(test_config: AppConfig) -> None:
    app = _build_test_app(test_config)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.delete(
            "/api/v1/_test/validate", headers={"Origin": test_config.CORS_ORIGINS[0]}
        )

    assert resp.status_code == 405
    body = resp.json()
    assert body["error_code"] == "METHOD_NOT_ALLOWED"
    assert isinstance(body["message"], str) and body["message"]
    assert "X-Request-ID" in resp.headers


async def test_unhandled_exception_does_not_reraise_and_keeps_cors_headers(
    test_config: AppConfig,
) -> None:
    app = _build_test_app(test_config)
    incoming_rid = "req-500-check-12345"
    # Default raise_app_exceptions=True verifies ServerErrorMiddleware/Uvicorn never receive
    # a re-raised exception after the 500 response is sent.
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get(
            "/api/v1/_test/boom",
            headers={
                "X-Request-ID": incoming_rid,
                "Origin": "http://localhost:5173",
            },
        )

    assert resp.status_code == 500
    assert resp.headers.get("X-Request-ID") == incoming_rid
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:5173"
    body = resp.json()
    assert body == {
        "error_code": "SERVER_ERROR",
        "message": "Something went wrong. Please try again.",
        "request_id": incoming_rid,
    }
    assert "secret-internal-db-failure" not in resp.text
    assert "Traceback" not in resp.text


class _ErrorWithHeaders(ApiError):
    def apply_to_response(self, response: Response) -> None:
        response.headers["Cache-Control"] = "no-store"
        response.set_cookie("first", "", max_age=0)
        response.set_cookie("second", "", max_age=0)


async def test_api_error_subclass_can_add_headers_but_keeps_the_envelope(
    test_config: AppConfig,
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/_test/with-headers")
    async def _with_headers() -> None:
        raise _ErrorWithHeaders(401, ErrorCode.UNAUTHENTICATED, "Please sign in again.")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/v1/_test/with-headers")

    assert resp.status_code == 401
    assert resp.json() == {"error_code": "UNAUTHENTICATED", "message": "Please sign in again."}
    assert resp.headers["cache-control"] == "no-store"
    assert len(resp.headers.get_list("set-cookie")) == 2
    assert "X-Request-ID" in resp.headers


def _documented_status_codes() -> set[tuple[int, str]]:
    repo_root = Path(__file__).resolve().parents[3]
    doc_path = repo_root / "docs" / "04-engineering" / "error-handling.md"
    content = doc_path.read_text(encoding="utf-8")
    return {
        (int(status), code)
        for status, code in re.findall(r"`(\d{3})\s+([A-Z][A-Z0-9_]+)`", content)
    }


def test_error_handling_doc_codes_match_enum() -> None:
    documented = _documented_status_codes()
    documented_codes = {code for _, code in documented}
    enum_codes = {member.value for member in ErrorCode}

    assert documented_codes, "No `NNN CODE` entries found in error-handling.md"
    assert documented_codes <= enum_codes, f"Missing in ErrorCode: {documented_codes - enum_codes}"
    assert enum_codes <= documented_codes, (
        f"Undocumented ErrorCode: {enum_codes - documented_codes}"
    )


def test_error_handling_doc_statuses_match_error_status() -> None:
    documented = _documented_status_codes()
    expected = {(status, code.value) for code, status in ERROR_STATUS.items()}

    assert set(ERROR_STATUS) == set(ErrorCode)
    assert documented == expected, (
        f"Doc-only: {documented - expected}; code-only: {expected - documented}"
    )


@pytest.mark.parametrize(
    ("status_code", "error_code"),
    [
        (400, "VALIDATION_ERROR"),
        (401, "UNAUTHENTICATED"),
        (403, "FORBIDDEN"),
        (404, "NOT_FOUND"),
        (409, "VALIDATION_ERROR"),
        (429, "RATE_LIMITED"),
    ],
)
async def test_framework_4xx_http_exception_mapping(
    status_code: int,
    error_code: str,
    test_config: AppConfig,
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/_test/http-error")
    async def _http_error() -> None:
        raise StarletteHTTPException(status_code)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/v1/_test/http-error")

    assert resp.status_code == status_code
    body = resp.json()
    assert set(body) == {"error_code", "message"}
    assert body["error_code"] == error_code
    assert body["message"] and body["message"] != HTTPStatus(status_code).phrase
    assert "X-Request-ID" in resp.headers


async def test_http_exception_keeps_developer_detail_for_4xx(test_config: AppConfig) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/_test/detail")
    async def _detail() -> None:
        raise StarletteHTTPException(400, detail="Pick a date first.")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/v1/_test/detail")

    assert resp.json() == {"error_code": "VALIDATION_ERROR", "message": "Pick a date first."}


@pytest.mark.parametrize(
    ("status_code", "error_code"),
    [(500, "SERVER_ERROR"), (502, "SERVER_ERROR"), (503, "SERVICE_UNAVAILABLE")],
)
async def test_framework_5xx_http_exception_hides_detail_and_returns_request_id(
    status_code: int,
    error_code: str,
    test_config: AppConfig,
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/_test/http-5xx")
    async def _http_5xx() -> None:
        raise StarletteHTTPException(status_code, detail="db host 10.0.0.5 refused connection")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/v1/_test/http-5xx")

    assert resp.status_code == status_code
    body = resp.json()
    assert body["error_code"] == error_code
    assert body["request_id"] == resp.headers["X-Request-ID"]
    assert "10.0.0.5" not in resp.text


async def test_api_error_5xx_includes_request_id(test_config: AppConfig) -> None:
    app = _build_test_app(test_config)
    incoming_rid = "req-api-503-check-1"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get(
            "/api/v1/_test/api-503",
            headers={"X-Request-ID": incoming_rid},
        )

    assert resp.status_code == 503
    assert resp.headers.get("X-Request-ID") == incoming_rid
    assert resp.json() == {
        "error_code": "SERVICE_UNAVAILABLE",
        "message": "Maintenance window.",
        "request_id": incoming_rid,
    }


async def test_uvicorn_unhandled_exception_logs_once_with_request_id(
    test_config: AppConfig,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = _build_test_app(test_config)
    async with (
        _attach_uvicorn_error_spy() as uv_spy,
        _run_uvicorn_server(app) as base_url,
        httpx.AsyncClient(base_url=base_url) as client,
    ):
        resp = await client.get(
            "/api/v1/_test/boom",
            headers={"Origin": "http://localhost:5173"},
        )
        follow_up = await client.get("/api/v1/_test/ok")

    generated_rid = resp.headers["X-Request-ID"]
    follow_up_rid = follow_up.headers["X-Request-ID"]
    assert resp.status_code == 500
    assert follow_up.status_code == 200
    assert follow_up_rid != generated_rid
    assert re.fullmatch(r"[0-9a-f]{32}", generated_rid)
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert resp.json() == {
        "error_code": "SERVER_ERROR",
        "message": "Something went wrong. Please try again.",
        "request_id": generated_rid,
    }

    entries = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    error_entries = [e for e in entries if e.get("level") == "ERROR"]
    assert len(error_entries) == 1
    assert error_entries[0]["logger"] == "app.core.errors"
    assert error_entries[0]["request_id"] == generated_rid
    assert "secret-internal-db-failure" in str(error_entries[0]["exc"])
    assert _uvicorn_error_logs(entries, uv_spy) == ([], [])
    access_entries = [e for e in entries if e.get("logger") == "app.access"]
    assert len(access_entries) == 2
    assert access_entries[0]["status"] == 500
    assert access_entries[0]["route"] == "/api/v1/_test/boom"
    assert access_entries[0]["request_id"] == generated_rid
    assert access_entries[1]["status"] == 200
    assert access_entries[1]["route"] == "/api/v1/_test/ok"
    assert access_entries[1]["request_id"] == follow_up_rid


async def test_uvicorn_background_task_exception_logs_once_with_request_id(
    test_config: AppConfig,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = _build_test_app(test_config)
    async with (
        _attach_uvicorn_error_spy() as uv_spy,
        _run_uvicorn_server(app) as base_url,
        httpx.AsyncClient(base_url=base_url) as client,
    ):
        resp = await client.get("/api/v1/_test/boom-background")

    assert resp.status_code == 200
    rid = resp.headers["X-Request-ID"]
    entries = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    error_entries = [e for e in entries if e.get("level") == "ERROR"]
    assert len(error_entries) == 1
    assert error_entries[0]["logger"] == "app.core.errors"
    assert error_entries[0]["request_id"] == rid
    assert "background-job-failure" in str(error_entries[0]["exc"])
    assert _uvicorn_error_logs(entries, uv_spy) == ([], [])


async def test_uvicorn_midstream_exception_logs_once_without_uvicorn_duplicate(
    test_config: AppConfig,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = _build_test_app(test_config)
    incoming_rid = "req-stream-500-1"

    async with (
        _attach_uvicorn_error_spy() as uv_spy,
        _run_uvicorn_server(app) as base_url,
        httpx.AsyncClient(base_url=base_url) as client,
    ):
        with pytest.raises((httpx.RemoteProtocolError, httpx.ReadError)):
            await client.get(
                "/api/v1/_test/boom-stream",
                headers={"X-Request-ID": incoming_rid},
            )
        follow_up = await client.get("/api/v1/_test/ok")

    assert follow_up.status_code == 200
    assert follow_up.headers["X-Request-ID"] != incoming_rid
    entries = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    error_entries = [e for e in entries if e.get("level") == "ERROR"]
    assert len(error_entries) == 1
    assert error_entries[0]["logger"] == "app.core.errors"
    assert error_entries[0]["request_id"] == incoming_rid
    assert "mid-stream-failure" in str(error_entries[0]["exc"])
    assert _uvicorn_error_logs(entries, uv_spy) == ([], [])
    access_entries = [e for e in entries if e.get("logger") == "app.access"]
    assert len(access_entries) == 2
    assert access_entries[0]["route"] == "/api/v1/_test/boom-stream"
    assert access_entries[0]["request_id"] == incoming_rid
    assert access_entries[1]["route"] == "/api/v1/_test/ok"
    assert access_entries[1]["request_id"] == follow_up.headers["X-Request-ID"]


async def test_uvicorn_outer_middleware_exception_hits_fallback_handler_once(
    test_config: AppConfig,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = _build_test_app(test_config)

    class _OuterExplodingMiddleware:
        def __init__(self, asgi_app: ASGIApp) -> None:
            self.asgi_app = asgi_app

        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] == "http" and scope.get("path") == "/api/v1/_test/outer-boom":
                raise RuntimeError("outer-middleware-failure")
            await self.asgi_app(scope, receive, send)

    # Added after create_app(), so LIFO ordering puts it outside RequestIdMiddleware
    # and directly under Starlette's ServerErrorMiddleware -> _handle_unexpected_exception.
    app.add_middleware(_OuterExplodingMiddleware)

    async with (
        _attach_uvicorn_error_spy() as uv_spy,
        _run_uvicorn_server(app) as base_url,
        httpx.AsyncClient(base_url=base_url) as client,
    ):
        resp = await client.get("/api/v1/_test/outer-boom")

    assert resp.status_code == 500
    header_rid = resp.headers["X-Request-ID"]
    assert re.fullmatch(r"[0-9a-f]{32}", header_rid)
    assert resp.json() == {
        "error_code": "SERVER_ERROR",
        "message": "Something went wrong. Please try again.",
        "request_id": header_rid,
    }
    assert "outer-middleware-failure" not in resp.text

    entries = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    error_entries = [e for e in entries if e.get("level") == "ERROR"]
    assert len(error_entries) == 1
    assert error_entries[0]["logger"] == "app.core.errors"
    assert error_entries[0]["request_id"] == header_rid
    assert "outer-middleware-failure" in str(error_entries[0]["exc"])
    assert _uvicorn_error_logs(entries, uv_spy) == ([], [])
