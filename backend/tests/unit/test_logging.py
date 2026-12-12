"""Unit tests for structured IST JSON logging, redaction, and access-log middleware."""

import json
import logging
import runpy
import signal
import sys
from collections.abc import Callable
from types import FrameType

import asyncpg  # type: ignore[import-untyped]
import httpx
import pytest
from fastapi import Request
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
    from app.worker import __main__ as worker

    # Deliver the stop signal as soon as the handler is installed so main() returns at once.
    def _fake_signal(signum: int, handler: Callable[[int, FrameType | None], None]) -> None:
        handler(signum, None)

    monkeypatch.setattr(signal, "signal", _fake_signal)
    monkeypatch.setattr(worker, "get_config", lambda: test_config)

    worker.main()

    entries = _parse_json_lines(capsys.readouterr().out)
    started = [e for e in entries if e.get("msg") == "worker started"]
    assert len(started) == 1
    assert started[0]["logger"] == "app.worker.__main__"
    assert str(started[0]["ts"]).endswith("+05:30")
    assert "request_id" not in started[0]


def test_worker_module_execution_logs_fixed_logger_name(
    test_config: AppConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def _fake_signal(signum: int, handler: Callable[[int, FrameType | None], None]) -> None:
        handler(signum, None)

    monkeypatch.delitem(sys.modules, "app.worker.__main__", raising=False)
    monkeypatch.setattr(signal, "signal", _fake_signal)
    monkeypatch.setattr("app.core.config.get_config", lambda: test_config)

    runpy.run_module("app.worker", run_name="__main__")

    entries = _parse_json_lines(capsys.readouterr().out)
    started = [e for e in entries if e.get("msg") == "worker started"]
    assert len(started) == 1
    assert started[0]["logger"] == "app.worker.__main__"
    assert str(started[0]["ts"]).endswith("+05:30")
    assert "request_id" not in started[0]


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
