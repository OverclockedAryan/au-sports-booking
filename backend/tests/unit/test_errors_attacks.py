"""Adversarial requests against the error envelope: bad bodies never become a ``500``, and a
``500`` never says more than the generic message and its request ID."""

import json
import logging
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import AppConfig
from app.core.errors import GENERIC_SERVER_ERROR_MESSAGE, ApiError, ErrorCode
from app.main import create_app
from tests.conftest import TEST_BASE_URL, TEST_DATABASE_URL, TEST_JWT_SECRET

ORIGIN = "http://localhost:5173"
EMAIL = "student.example@ahduni.edu.in"
SECRETS = (TEST_DATABASE_URL, "test-pass", TEST_JWT_SECRET, EMAIL)


class _Booking(BaseModel):
    email: str
    spots: int


class _Me(BaseModel):
    id: int
    full_name: str


def _app(config: AppConfig) -> FastAPI:
    app = create_app(config)

    @app.post("/api/v1/_test/book")
    async def _book(payload: _Booking) -> dict[str, int]:
        return {"spots": payload.spots}

    @app.get("/api/v1/_test/raise/{kind}")
    async def _raise(kind: str) -> None:
        secret_text = f"connect {TEST_DATABASE_URL} as {EMAIL} with {TEST_JWT_SECRET}"
        if kind == "runtime":
            raise RuntimeError(secret_text)
        if kind == "key":
            raise KeyError(secret_text)
        if kind == "group":
            raise ExceptionGroup("task group", [ValueError(secret_text), OSError(secret_text)])
        if kind == "recursion":
            raise RecursionError(secret_text)
        if kind == "api-500":
            raise ApiError(500, ErrorCode.SERVER_ERROR, GENERIC_SERVER_ERROR_MESSAGE)
        raise StarletteHTTPException(int(kind), detail=secret_text)

    @app.get("/api/v1/_test/bad-response", response_model=_Me)
    async def _bad_response() -> dict[str, Any]:
        # A response the model rejects: FastAPI raises ResponseValidationError (a 500).
        return {"id": "not-a-number", "full_name": EMAIL}

    return app


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=TEST_BASE_URL)


def _assert_generic_500(resp: httpx.Response) -> None:
    assert resp.status_code == 500
    body = resp.json()
    assert body == {
        "error_code": "SERVER_ERROR",
        "message": GENERIC_SERVER_ERROR_MESSAGE,
        "request_id": resp.headers["X-Request-ID"],
    }
    for secret in SECRETS:
        assert secret not in resp.text


# --- 500s are always the generic envelope -----------------------------------------------------


@pytest.mark.parametrize("kind", ["runtime", "key", "group", "recursion", "api-500"])
async def test_every_unexpected_failure_is_the_generic_500(
    test_config: AppConfig, kind: str
) -> None:
    async with _client(_app(test_config)) as client:
        resp = await client.get(f"/api/v1/_test/raise/{kind}")

    _assert_generic_500(resp)


async def test_a_response_model_mismatch_is_the_generic_500_and_logs_no_body(
    test_config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    async with _client(_app(test_config)) as client:
        resp = await client.get("/api/v1/_test/bad-response")

    _assert_generic_500(resp)
    out = capsys.readouterr().out
    entries = [json.loads(line) for line in out.splitlines() if line.strip()]
    [error] = [e for e in entries if e.get("msg") == "Unhandled server exception"]
    assert "ResponseValidationError: [message hidden]" in str(error["exc"])
    assert EMAIL not in out
    assert "not-a-number" not in out


@pytest.mark.parametrize("status_code", [500, 501, 502, 504, 599])
async def test_a_5xx_http_exception_never_shows_its_detail(
    test_config: AppConfig, status_code: int
) -> None:
    async with _client(_app(test_config)) as client:
        resp = await client.get(f"/api/v1/_test/raise/{status_code}")

    assert resp.status_code == status_code
    assert resp.json()["error_code"] == "SERVER_ERROR"
    assert resp.json()["request_id"] == resp.headers["X-Request-ID"]
    for secret in SECRETS:
        assert secret not in resp.text


@pytest.mark.parametrize("status_code", [402, 410, 413, 418, 451])
async def test_an_undocumented_4xx_keeps_its_status_and_becomes_validation_error(
    test_config: AppConfig, status_code: int
) -> None:
    async with _client(_app(test_config)) as client:
        resp = await client.get(f"/api/v1/_test/raise/{status_code}")

    assert resp.status_code == status_code
    body = resp.json()
    assert body["error_code"] == "VALIDATION_ERROR"
    assert "request_id" not in body  # only 5xx bodies carry it


async def test_a_non_string_4xx_detail_falls_back_to_the_default_message(
    test_config: AppConfig,
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/_test/dict-detail")
    async def _dict_detail() -> None:
        raise StarletteHTTPException(404, detail={"email": EMAIL})  # type: ignore[arg-type]

    async with _client(app) as client:
        resp = await client.get("/api/v1/_test/dict-detail")

    assert resp.json() == {"error_code": "NOT_FOUND", "message": "We couldn't find that."}


# --- Bad request bodies are 4xx, never 500, and never echoed ------------------------------------


_BAD_BODIES: dict[str, tuple[bytes, str]] = {
    "truncated-json": (b'{"email": "' + EMAIL.encode(), "application/json"),
    "invalid-utf-8": (b'{"email": "\xff\xfe", "spots": 1}', "application/json"),
    "deeply-nested": (b"[" * 100_000 + b"]" * 100_000, "application/json"),
    "huge-integer": (b'{"email": "a", "spots": ' + b"9" * 5_000 + b"}", "application/json"),
    "huge-float": (b'{"email": "a", "spots": 1e999}', "application/json"),
    "nan": (b'{"email": "a", "spots": NaN}', "application/json"),
    "array-not-object": (b'["' + EMAIL.encode() + b'", 1]', "application/json"),
    "array-for-string": (b'{"email": ["' + EMAIL.encode() + b'"], "spots": 1}', "application/json"),
    "object-for-int": (b'{"email": "a", "spots": {"$gt": 0}}', "application/json"),
    "null-body": (b"null", "application/json"),
    "empty-body": (b"", "application/json"),
    "bom-prefixed": (b'\xef\xbb\xbf{"email": "a", "spots": "x"}', "application/json"),
    "not-json-content-type": (b'{"email": "a", "spots": 1}', "text/plain"),
    "form-encoded": (b"email=" + EMAIL.encode() + b"&spots=x", "application/x-www-form-urlencoded"),
    "duplicate-keys": (
        b'{"email": "a", "spots": 1, "spots": "' + EMAIL.encode() + b'"}',
        "application/json",
    ),
}


@pytest.mark.parametrize("case", list(_BAD_BODIES))
async def test_a_malformed_body_is_a_4xx_validation_error_without_echo(
    test_config: AppConfig, case: str
) -> None:
    body, content_type = _BAD_BODIES[case]

    async with _client(_app(test_config)) as client:
        resp = await client.post(
            "/api/v1/_test/book",
            content=body,
            headers={"Content-Type": content_type, "Origin": ORIGIN},
        )

    assert 400 <= resp.status_code < 500, resp.text
    payload = resp.json()
    assert payload["error_code"] == "VALIDATION_ERROR"
    assert set(payload) <= {"error_code", "message", "details"}
    assert EMAIL not in resp.text
    for error in payload.get("details", {}).get("errors", []):
        assert set(error) == {"loc", "msg", "type"}


async def test_many_validation_errors_are_all_returned_without_input(
    test_config: AppConfig,
) -> None:
    app = create_app(test_config)

    class _Many(BaseModel):
        items: list[int]

    @app.post("/api/v1/_test/many")
    async def _many(payload: _Many) -> int:
        return len(payload.items)

    async with _client(app) as client:
        resp = await client.post(
            "/api/v1/_test/many",
            json={"items": [f"{i}-{EMAIL}" for i in range(50)]},
            headers={"Origin": ORIGIN},
        )

    assert resp.status_code == 422
    errors = resp.json()["details"]["errors"]
    assert len(errors) == 50
    assert errors[0]["loc"] == ["body", "items", 0]
    assert EMAIL not in resp.text


async def test_an_unknown_path_with_personal_data_is_not_echoed(test_config: AppConfig) -> None:
    async with _client(_app(test_config)) as client:
        resp = await client.get(f"/api/v1/users/{EMAIL}/../../etc/passwd?q={EMAIL}")

    assert resp.status_code == 404
    assert resp.json() == {"error_code": "NOT_FOUND", "message": "We couldn't find that."}
    assert EMAIL not in resp.text


async def test_unhandled_errors_are_logged_once_each_with_their_own_request_id(
    test_config: AppConfig, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="app.core.errors"):
        async with _client(_app(test_config)) as client:
            first = await client.get("/api/v1/_test/raise/runtime")
            second = await client.get("/api/v1/_test/raise/key")

    records = [r for r in caplog.records if r.name == "app.core.errors"]
    assert len(records) == 2
    assert first.json()["request_id"] != second.json()["request_id"]
