"""Unit tests for structured IST JSON logging, redaction, and access-log middleware."""

import json
import logging
import runpy
import sys
from collections.abc import Callable
from pathlib import Path

import asyncpg  # type: ignore[import-untyped]
import httpx
import pytest
from fastapi import Request
from fastapi.exceptions import ResponseValidationError
from pydantic import BaseModel, ValidationError
from sqlalchemy.dialects.postgresql.asyncpg import (
    AsyncAdapt_asyncpg_connection,
    AsyncAdapt_asyncpg_dbapi,
)
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core.config import AppConfig
from app.core.logging import JsonFormatter, _DuplicateUvicornErrorFilter, configure_logging
from app.main import create_app


def _parse_json_lines(raw: str) -> list[dict[str, object]]:
    lines = [line for line in raw.splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


def test_json_logging_outputs_ist_and_redacts_pii_and_tokens(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")
    log = logging.getLogger("tests.redaction")

    fake_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTYifQ.signature_part"
    log.info(
        "auth check with %s",
        fake_jwt,
        extra={
            "email": "a@ahduni.edu.in",
            "token": "abc-secret-token",
            "password": "my-db-password",
            "csrf_token": "csrf-val",
            "nested": {"authorization": "Bearer secret", "safe": "ok"},
            "safe_count": 3,
        },
    )

    out = capsys.readouterr().out
    assert "a@ahduni.edu.in" not in out
    assert "abc-secret-token" not in out
    assert "my-db-password" not in out
    assert "csrf-val" not in out
    assert "Bearer secret" not in out
    assert fake_jwt not in out

    entries = _parse_json_lines(out)
    assert len(entries) == 1
    entry = entries[0]
    assert isinstance(entry["ts"], str) and entry["ts"].endswith("+05:30")
    assert entry["level"] == "INFO"
    assert entry["logger"] == "tests.redaction"
    assert "[REDACTED_JWT]" in str(entry["msg"])
    assert entry["email"] == "[REDACTED]"
    assert entry["token"] == "[REDACTED]"  # noqa: S105
    assert entry["safe_count"] == 3


def test_uvicorn_loggers_configured_and_access_disabled() -> None:
    configure_logging("INFO")

    for name in ("uvicorn", "uvicorn.error"):
        uv_logger = logging.getLogger(name)
        assert uv_logger.handlers
        assert isinstance(uv_logger.handlers[0].formatter, JsonFormatter)
        assert uv_logger.propagate is False

    uv_access = logging.getLogger("uvicorn.access")
    assert uv_access.disabled is True
    assert uv_access.handlers == []


def test_configure_logging_is_idempotent_for_duplicate_uvicorn_filter() -> None:
    configure_logging("INFO")
    configure_logging("DEBUG")

    uv_error = logging.getLogger("uvicorn.error")
    dedupe_filters = [f for f in uv_error.filters if isinstance(f, _DuplicateUvicornErrorFilter)]
    assert len(dedupe_filters) == 1
    assert len(uv_error.handlers) == 1


def test_uvicorn_error_still_logs_untracked_exceptions(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")
    try:
        raise RuntimeError("uvicorn-startup-failure")
    except RuntimeError as exc:
        logging.getLogger("uvicorn.error").error("Exception in ASGI application", exc_info=exc)

    entries = _parse_json_lines(capsys.readouterr().out)
    assert len(entries) == 1
    assert entries[0]["logger"] == "uvicorn.error"
    assert entries[0]["level"] == "ERROR"
    assert "uvicorn-startup-failure" in str(entries[0]["exc"])


async def test_access_log_records_route_template_client_ip_user_id_and_no_query(
    test_config: AppConfig,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/bookings/{booking_id}")
    async def _get_booking(booking_id: str, request: Request) -> dict[str, str]:
        request.state.user_id = "user-uuid-1234"
        return {"id": booking_id}

    rid = "req-access-log-0001"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get(
            "/api/v1/bookings/999?q=student@ahduni.edu.in",
            headers={
                "X-Request-ID": rid,
                "X-Forwarded-For": "203.0.113.10, 10.0.0.1",
            },
        )

    assert resp.status_code == 200
    out = capsys.readouterr().out
    entries = _parse_json_lines(out)
    access_entries = [e for e in entries if e.get("logger") == "app.access"]
    assert len(access_entries) == 1
    entry = access_entries[0]
    serialized = json.dumps(entry)
    assert "student@ahduni.edu.in" not in serialized
    assert "/api/v1/bookings/999" not in serialized
    assert isinstance(entry["ts"], str) and entry["ts"].endswith("+05:30")
    assert entry["request_id"] == rid
    assert entry["method"] == "GET"
    assert entry["route"] == "/api/v1/bookings/{booking_id}"
    assert entry["status"] == 200
    assert isinstance(entry["duration_ms"], (int, float))
    assert entry["client_ip"] == "203.0.113.10"
    assert entry["user_id"] == "user-uuid-1234"


async def test_health_endpoints_log_at_debug_level(
    test_config: AppConfig,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/health/live")
    async def _live() -> dict[str, str]:
        return {"status": "ok"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/v1/health/live")

    assert resp.status_code == 200
    out = capsys.readouterr().out
    access_entries = [e for e in _parse_json_lines(out) if e.get("logger") == "app.access"]
    assert access_entries == []

    with caplog.at_level(logging.DEBUG, logger="app.access"):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            debug_resp = await client.get("/api/v1/health/live")

    assert debug_resp.status_code == 200
    assert any(rec.name == "app.access" and rec.levelno == logging.DEBUG for rec in caplog.records)


def test_configure_logging_preserves_pytest_caplog(
    test_config: AppConfig,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app(test_config)
    assert app is not None

    with caplog.at_level(logging.WARNING, logger="tests.caplog_check"):
        logging.getLogger("tests.caplog_check").warning("Database check failed: OSError")

    assert any("OSError" in rec.getMessage() for rec in caplog.records)


async def test_access_log_ignores_non_ip_forwarded_for(
    test_config: AppConfig,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/_test/xff")
    async def _xff() -> dict[str, bool]:
        return {"ok": True}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("198.51.100.7", 1234)),
        base_url="http://testserver",
    ) as client:
        await client.get("/api/v1/_test/xff", headers={"X-Forwarded-For": "a@ahduni.edu.in"})

    out = capsys.readouterr().out
    assert "a@ahduni.edu.in" not in out
    access_entries = [e for e in _parse_json_lines(out) if e.get("logger") == "app.access"]
    assert access_entries[0]["client_ip"] == "198.51.100.7"


def test_formatter_drops_uvicorn_color_message_and_uses_record_time(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")
    logging.getLogger("uvicorn.error").info(
        "Started server process", extra={"color_message": "\x1b[36mStarted\x1b[0m"}
    )

    entries = _parse_json_lines(capsys.readouterr().out)
    assert len(entries) == 1
    assert "color_message" not in entries[0]
    assert entries[0]["logger"] == "uvicorn.error"
    assert str(entries[0]["ts"]).endswith("+05:30")


def test_worker_entrypoint_configures_json_logging(
    test_config: AppConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from app.worker import runner

    async def _no_loops(*_args: object) -> None:
        return None

    monkeypatch.setattr(runner, "get_config", lambda: test_config)
    monkeypatch.setattr(runner, "run_worker", _no_loops)

    runner.main()

    entries = _parse_json_lines(capsys.readouterr().out)
    started = [e for e in entries if e.get("msg") == "worker started"]
    assert len(started) == 1
    assert started[0]["logger"] == "app.worker"
    assert str(started[0]["ts"]).endswith("+05:30")
    assert "request_id" not in started[0]
    assert any(e.get("msg") == "worker stopped" for e in entries)


def test_worker_module_execution_calls_main(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.delitem(sys.modules, "app.worker.__main__", raising=False)
    monkeypatch.setattr("app.worker.runner.main", lambda: calls.append("main"))

    runpy.run_module("app.worker", run_name="__main__")

    assert calls == ["main"]


# --- Database errors never reach the log with their text -----------------------------------

_DBAPI = AsyncAdapt_asyncpg_dbapi(asyncpg)  # type: ignore[no-untyped-call]
_EMAIL = "aarav.patel@ahduni.edu.in"
_NAME = "Aarav Patel"
_STATEMENT = "INSERT INTO users (email, full_name) VALUES ($1::VARCHAR, $2::VARCHAR)"


def _duplicate_email_error() -> IntegrityError:
    """A ``uq_users_email`` violation wrapped exactly as SQLAlchemy's asyncpg dialect wraps it."""
    driver_error = asyncpg.exceptions.UniqueViolationError.new(
        {
            "C": "23505",
            "M": 'duplicate key value violates unique constraint "uq_users_email"',
            "D": f"Key (email)=({_EMAIL}) already exists.",
            "n": "uq_users_email",
            "S": "ERROR",
        }
    )
    try:
        AsyncAdapt_asyncpg_connection._handle_exception_no_connection(_DBAPI, driver_error)
    except Exception as adapter_error:
        wrapped = DBAPIError.instance(_STATEMENT, (_EMAIL, _NAME), adapter_error, _DBAPI.Error)
        assert isinstance(wrapped, IntegrityError)
        # SQLAlchemy raises it "from" the adapter error, whose cause is the asyncpg error.
        wrapped.__cause__ = adapter_error
        return wrapped
    raise AssertionError("the asyncpg adapter did not raise")


def _logged_exception_text(raise_it: Callable[[], None]) -> str:
    try:
        raise_it()
    except Exception:
        exc_info = sys.exc_info()
    record = logging.LogRecord("tests.db", logging.ERROR, __file__, 1, "boom", None, exc_info)
    entry = json.loads(JsonFormatter().format(record))
    return str(entry["exc"])


def _assert_no_row_values(text: str) -> None:
    for leaked in (_EMAIL, _NAME, "DETAIL", "Key (email)", "[parameters", "[SQL", "VALUES ($1"):
        assert leaked not in text


def test_database_error_text_is_replaced_by_a_safe_summary() -> None:
    error = _duplicate_email_error()
    assert _EMAIL in str(error)  # what would leak without the formatter

    def raise_it() -> None:
        raise error

    text = _logged_exception_text(raise_it)

    _assert_no_row_values(text)
    assert "Traceback (most recent call last):" in text
    assert "in raise_it" in text  # frames are kept
    assert (
        "sqlalchemy.exc.IntegrityError: [message hidden] sqlstate=23505 constraint=uq_users_email"
    ) in text
    # The cause chain is kept too, as summaries.
    assert "The above exception was the direct cause of the following exception:" in text
    assert "asyncpg.exceptions.UniqueViolationError: [message hidden] sqlstate=23505" in text


def test_wrappers_of_a_database_error_lose_their_message_too() -> None:
    def raise_it() -> None:
        try:
            raise _duplicate_email_error()
        except IntegrityError as exc:
            # A wrapper that repeats a value from the row.
            raise RuntimeError(f"could not save {_NAME}") from exc

    text = _logged_exception_text(raise_it)

    _assert_no_row_values(text)
    assert "builtins.RuntimeError: [message hidden]" in text
    assert text.count("Traceback (most recent call last):") == 3


def test_a_database_error_in_the_context_is_found() -> None:
    def raise_it() -> None:
        try:
            raise _duplicate_email_error()
        except IntegrityError:
            raise KeyError(_EMAIL)  # noqa: B904 - implicit context on purpose

    text = _logged_exception_text(raise_it)

    _assert_no_row_values(text)
    assert "During handling of the above exception, another exception occurred:" in text


def test_other_exceptions_keep_their_message() -> None:
    def raise_it() -> None:
        raise ValueError("slot length must be positive")

    text = _logged_exception_text(raise_it)

    assert "ValueError: slot length must be positive" in text


# --- Exception groups: the members are printed too, so they are searched too ---------------


def test_a_database_error_inside_an_exception_group_is_hidden() -> None:
    def raise_it() -> None:
        try:
            raise _duplicate_email_error()
        except IntegrityError as exc:
            # A TaskGroup / anyio task group re-raises its children's errors as a group.
            raise ExceptionGroup("unhandled errors in a TaskGroup", [exc]) from None

    text = _logged_exception_text(raise_it)

    _assert_no_row_values(text)
    assert "builtins.ExceptionGroup: [message hidden]" in text
    assert "sub-exception 1 of 1" in text
    assert (
        "sqlalchemy.exc.IntegrityError: [message hidden] sqlstate=23505 constraint=uq_users_email"
    ) in text
    assert "in raise_it" in text  # frames of the member are kept


_UNRELATED = "an unrelated failure"


def test_a_database_error_in_a_nested_group_and_in_a_members_cause_is_hidden() -> None:
    def failing_member() -> RuntimeError:
        try:
            raise _duplicate_email_error()
        except IntegrityError as exc:
            try:
                raise RuntimeError(f"could not save {_NAME}") from exc
            except RuntimeError as wrapper:
                return wrapper

    def raise_it() -> None:
        inner = ExceptionGroup("inner", [failing_member()])
        raise ExceptionGroup("outer", [ValueError(_UNRELATED), inner])

    text = _logged_exception_text(raise_it)

    _assert_no_row_values(text)
    assert _UNRELATED not in text  # every message in the tree is dropped, as for chains
    assert "builtins.RuntimeError: [message hidden]" in text
    assert "asyncpg.exceptions.UniqueViolationError: [message hidden] sqlstate=23505" in text


def test_a_group_without_a_database_or_validation_error_keeps_its_messages() -> None:
    def raise_it() -> None:
        raise ExceptionGroup("two failures", [ValueError("first"), KeyError("second")])

    text = _logged_exception_text(raise_it)

    assert "two failures" in text
    assert "first" in text


def test_a_self_referencing_group_does_not_loop_forever() -> None:
    member = ValueError("member")
    group = ExceptionGroup("loop", [member])
    member.__context__ = group  # a cycle through the group
    error = _duplicate_email_error()
    group.__context__ = error

    def raise_it() -> None:
        raise group

    text = _logged_exception_text(raise_it)

    _assert_no_row_values(text)
    assert "builtins.ValueError: [message hidden]" in text


# --- Validation errors quote their input, which may be a request or response body -----------


class _Payload(BaseModel):
    phone: int
    seats: int


def _validation_error() -> ValidationError:
    try:
        _Payload.model_validate({"phone": _EMAIL, "seats": _NAME})
    except ValidationError as exc:
        return exc
    raise AssertionError("validation passed")


def test_a_pydantic_validation_error_is_logged_without_its_input() -> None:
    error = _validation_error()
    assert _NAME in str(error)  # what would leak without the formatter

    def raise_it() -> None:
        raise error

    text = _logged_exception_text(raise_it)

    assert _NAME not in text
    assert _EMAIL not in text
    assert "input_value" not in text
    assert "pydantic_core._pydantic_core.ValidationError: [message hidden]" in text
    assert "errors=2" in text
    assert "phone (int_parsing), seats (int_parsing)" in text  # loc and type are kept
    assert "in raise_it" in text


def test_a_response_validation_error_is_logged_without_the_response_body() -> None:
    # FastAPI raises this (logged as a 500) when an endpoint returns data its model rejects.
    error = ResponseValidationError(
        [
            {
                "type": "missing",
                "loc": ("response", "full_name"),
                "msg": "Field required",
                "input": {"email": _EMAIL, "id_card_front_path": "ab/cd.webp"},
            }
        ]
    )
    assert _EMAIL in str(error)

    def raise_it() -> None:
        raise error

    text = _logged_exception_text(raise_it)

    assert _EMAIL not in text
    assert "ab/cd.webp" not in text
    assert "fastapi.exceptions.ResponseValidationError: [message hidden] errors=1" in text
    assert "response.full_name (missing)" in text


def test_a_wrapper_of_a_validation_error_loses_its_message_too() -> None:
    def raise_it() -> None:
        try:
            raise _validation_error()
        except ValidationError as exc:
            raise RuntimeError(f"bad payload for {_NAME}") from exc

    text = _logged_exception_text(raise_it)

    assert _NAME not in text
    assert "builtins.RuntimeError: [message hidden]" in text


def test_validation_error_locations_drop_keys_that_are_not_plain_names() -> None:
    # An unexpected key is part of the location, and it is client input (here an email).
    error = ResponseValidationError(
        [
            {"type": "extra_forbidden", "loc": ("body", _EMAIL), "msg": "Extra inputs"},
            {"type": "int_parsing", "loc": ("body", "items", 3, "seats"), "msg": "Not int"},
        ]
    )

    def raise_it() -> None:
        raise error

    text = _logged_exception_text(raise_it)

    assert _EMAIL not in text
    assert "body.? (extra_forbidden)" in text
    assert "body.items.3.seats (int_parsing)" in text


def test_only_the_first_ten_validation_errors_are_described() -> None:
    error = ResponseValidationError(
        [{"type": "missing", "loc": ("response", f"f{i}"), "msg": "x"} for i in range(12)]
    )

    def raise_it() -> None:
        raise error

    text = _logged_exception_text(raise_it)

    assert "errors=12" in text
    assert "response.f9 (missing), ..." in text
    assert "f10" not in text


class _BrokenValidationError(ResponseValidationError):
    def errors(self) -> list[object]:
        raise RuntimeError(_EMAIL)


def test_a_validation_error_that_cannot_list_its_errors_still_hides_its_message() -> None:
    def raise_it() -> None:
        raise _BrokenValidationError([{"input": _EMAIL}])

    text = _logged_exception_text(raise_it)

    assert _EMAIL not in text
    assert "_BrokenValidationError: [message hidden] errors=0" in text


# --- Attacks: log injection, values the redactor cannot walk, spoofed client IPs --------------

_FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.c2lnbmF0dXJlX3BhcnQ"


class _Holder:
    """A value json.dumps cannot encode, whose str() quotes a JWT."""

    def __str__(self) -> str:
        return f"holder({_FAKE_JWT})"


def test_a_jwt_inside_a_value_the_redactor_cannot_walk_is_still_masked(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")

    logging.getLogger("tests.redaction").warning(
        "odd values",
        extra={
            "seen": {_FAKE_JWT},
            "frozen": frozenset({_FAKE_JWT}),
            "raw": _FAKE_JWT.encode(),
            "obj": _Holder(),
            "nested": {"items": [{"deep": (_Holder(),)}]},
        },
    )

    out = capsys.readouterr().out
    assert _FAKE_JWT not in out
    [entry] = _parse_json_lines(out)
    assert "[REDACTED_JWT]" in str(entry["seen"])
    assert "[REDACTED_JWT]" in str(entry["obj"])


@pytest.mark.parametrize(
    "injected",
    [
        'x\n{"level": "CRITICAL", "msg": "forged"}',
        "x\r\nINFO forged line",
        "x\u2028forged",
        "x\x1b[31mred",
        "x\x00null",
    ],
)
def test_newlines_and_control_characters_never_split_a_log_line(
    capsys: pytest.CaptureFixture[str], injected: str
) -> None:
    configure_logging("INFO")

    logging.getLogger("tests.injection").warning(
        "value %s", injected, extra={"reason": injected, "nested": {"why": injected}}
    )

    out = capsys.readouterr().out
    lines = [line for line in out.split("\n") if line.strip()]
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["level"] == "WARNING"
    assert entry["reason"] == injected  # kept, but escaped inside one JSON string


@pytest.mark.parametrize(
    "key", ["Email", "USER_EMAIL", "x_csrf", "refresh_Token", "jwtClaims", "db_PASSWORD"]
)
def test_sensitive_extra_keys_are_masked_whatever_their_case(
    capsys: pytest.CaptureFixture[str], key: str
) -> None:
    configure_logging("INFO")

    logging.getLogger("tests.redaction").info("keys", extra={key: "visible-value-123"})

    out = capsys.readouterr().out
    assert "visible-value-123" not in out
    assert _parse_json_lines(out)[0][key] == "[REDACTED]"


async def test_access_log_survives_odd_methods_and_paths(
    test_config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    app = create_app(test_config)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp = await client.request("PROPFIND", "/api/v1/%0a%22forged%22/../x?q=a@ahduni.edu.in")

    assert resp.status_code in {403, 404, 405}
    out = capsys.readouterr().out
    [access] = [e for e in _parse_json_lines(out) if e.get("logger") == "app.access"]
    assert access["method"] == "PROPFIND"
    assert access["route"] == "unmatched"
    # The app's own lines only (httpx, the test client, logs the URL it requested).
    app_lines = json.dumps(
        [e for e in _parse_json_lines(out) if str(e["logger"]).startswith("app.")]
    )
    assert "a@ahduni.edu.in" not in app_lines
    assert "forged" not in app_lines


@pytest.mark.parametrize(
    "forwarded_for",
    ["2001:db8::1, 10.0.0.1", "  203.0.113.10  ", "203.0.113.10:4444, 10.0.0.1", "", ","],
)
async def test_access_log_client_ip_is_always_an_ip_or_the_socket_peer(
    test_config: AppConfig, capsys: pytest.CaptureFixture[str], forwarded_for: str
) -> None:
    app = create_app(test_config)

    @app.get("/api/v1/_test/ip")
    async def _ip() -> dict[str, bool]:
        return {"ok": True}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("198.51.100.7", 1234)),
        base_url="http://testserver",
    ) as client:
        await client.get("/api/v1/_test/ip", headers={"X-Forwarded-For": forwarded_for})

    out = capsys.readouterr().out
    [access] = [e for e in _parse_json_lines(out) if e.get("logger") == "app.access"]
    expected = {"2001:db8::1, 10.0.0.1": "2001:db8::1", "  203.0.113.10  ": "203.0.113.10"}
    assert access["client_ip"] == expected.get(forwarded_for, "198.51.100.7")


_NGINX_CONF = Path(__file__).resolve().parents[3] / "deploy" / "nginx" / "conf.d" / "default.conf"


async def test_a_client_cannot_choose_the_logged_client_ip_through_nginx(
    test_config: AppConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    conf = _NGINX_CONF.read_text(encoding="utf-8")
    real_client, nginx_peer = "192.0.2.44", "172.18.0.5"
    # What nginx forwards for a client that sent "X-Forwarded-For: 203.0.113.99".
    if "$proxy_add_x_forwarded_for" in conf:
        forwarded = f"203.0.113.99, {real_client}"
    else:
        forwarded = real_client
    app = create_app(test_config)

    @app.get("/api/v1/_test/spoof")
    async def _spoof() -> dict[str, bool]:
        return {"ok": True}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(nginx_peer, 1234)),
        base_url="http://testserver",
    ) as client:
        await client.get("/api/v1/_test/spoof", headers={"X-Forwarded-For": forwarded})

    out = capsys.readouterr().out
    [access] = [e for e in _parse_json_lines(out) if e.get("logger") == "app.access"]
    assert access["client_ip"] == real_client
