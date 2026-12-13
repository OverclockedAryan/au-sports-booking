"""Unit tests for /api/v1/health and /api/v1/health/live endpoints."""

import asyncio
import logging
import re
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.api.deps import get_session
from app.api.v1 import health
from app.core.config import AppConfig
from app.main import create_app


def _health_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """Only this module's log records (the HTTP test client and app-wide logging also log)."""
    return [rec for rec in caplog.records if rec.name == "app.api.v1.health"]


READY_OK = {"status": "ok", "checks": {"database": "ok"}}
LEAKY_DSN = "postgresql+asyncpg://secret_user:secret_pass@db.internal:5432/sports"
LEAK_MARKERS = ("secret_user", "secret_pass", "db.internal", "5432", "postgresql")


class _HealthySession:
    async def execute(self, _statement: Any) -> int:
        return 1


class _FailingSession:
    async def execute(self, _statement: Any) -> int:
        raise OSError(f"connection refused to {LEAKY_DSN}")


class _HangingSession:
    async def execute(self, _statement: Any) -> int:
        await asyncio.sleep(10)
        return 1


class _SessionTracker:
    """Session dependency override that records whether its cleanup ran."""

    def __init__(self, session: Any, *, cleanup_delay: float = 0.0) -> None:
        self.session = session
        self.cleanup_delay = cleanup_delay
        self.closed = False

    async def __call__(self) -> AsyncIterator[Any]:
        try:
            yield self.session
        finally:
            if self.cleanup_delay:
                # Simulates a rollback / connection release that is slow on a dead DB.
                await asyncio.sleep(self.cleanup_delay)
            self.closed = True


def _app(config: AppConfig, override: Callable[[], AsyncIterator[Any]] | None = None) -> FastAPI:
    app = create_app(config)
    if override is not None:
        app.dependency_overrides[get_session] = override
    return app


def _client(app: FastAPI) -> httpx.AsyncClient:
    # ASGITransport does not run the lifespan, so no engine or session factory is created.
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


def _assert_no_leaks(text: str) -> None:
    for marker in LEAK_MARKERS:
        assert marker not in text


def _assert_unavailable_envelope(resp: httpx.Response, *, expected_rid: str | None = None) -> None:
    assert resp.status_code == 503
    assert resp.headers.get("cache-control") == "no-store"
    header_rid = resp.headers["X-Request-ID"]
    if expected_rid is not None:
        assert header_rid == expected_rid
    else:
        assert re.fullmatch(r"[0-9a-f]{32}", header_rid)
    assert resp.json() == {
        "error_code": "SERVICE_UNAVAILABLE",
        "message": "The service is temporarily unavailable. Please try again shortly.",
        "request_id": header_rid,
        "status": "unavailable",
        "checks": {"database": "error"},
    }
    _assert_no_leaks(resp.text)


async def test_health_live_returns_200_without_db(test_config: AppConfig) -> None:
    app = _app(test_config)

    async with _client(app) as client:
        resp = await client.get("/api/v1/health/live")
        openapi = await client.get("/api/v1/openapi.json")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert resp.headers.get("cache-control") == "no-store"
    paths = openapi.json()["paths"]
    assert "/api/v1/health/live" not in paths
    assert "/api/v1/health" not in paths


async def test_health_ready_returns_200_when_db_ok(
    test_config: AppConfig, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = _SessionTracker(_HealthySession())
    app = _app(test_config, tracker)

    with caplog.at_level(logging.DEBUG, logger="app.api.v1.health"):
        async with _client(app) as client:
            resp = await client.get("/api/v1/health")

    assert resp.status_code == 200
    assert resp.json() == READY_OK
    assert resp.headers.get("cache-control") == "no-store"
    assert tracker.closed
    assert [rec.levelno for rec in _health_records(caplog)] == [logging.DEBUG]


async def test_health_ready_returns_503_when_session_factory_missing(
    test_config: AppConfig, caplog: pytest.LogCaptureFixture
) -> None:
    # No lifespan has run, so app.state has no session factory and get_session raises.
    app = _app(test_config)
    incoming_rid = "req-health-missing-db-1"

    with caplog.at_level(logging.WARNING, logger="app.api.v1.health"):
        async with _client(app) as client:
            ready_resp = await client.get(
                "/api/v1/health",
                headers={"X-Request-ID": incoming_rid, "Origin": "http://localhost:5173"},
            )
            live_resp = await client.get("/api/v1/health/live")

    _assert_unavailable_envelope(ready_resp, expected_rid=incoming_rid)
    assert ready_resp.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert live_resp.status_code == 200
    assert live_resp.json() == {"status": "ok"}
    assert [rec.getMessage() for rec in _health_records(caplog)] == [
        "health readiness check failed: RuntimeError"
    ]


async def test_health_ready_returns_503_on_oserror_without_leaking_dsn(
    test_config: AppConfig, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = _SessionTracker(_FailingSession())
    app = _app(test_config, tracker)

    with caplog.at_level(logging.DEBUG, logger="app.api.v1.health"):
        async with _client(app) as client:
            ready_resp = await client.get("/api/v1/health")
            live_resp = await client.get("/api/v1/health/live")

    _assert_unavailable_envelope(ready_resp)
    assert live_resp.status_code == 200
    assert live_resp.json() == {"status": "ok"}
    assert tracker.closed

    warnings = [rec for rec in _health_records(caplog) if rec.levelno == logging.WARNING]
    assert [rec.getMessage() for rec in warnings] == ["health readiness check failed: OSError"]
    for rec in _health_records(caplog):
        _assert_no_leaks(rec.getMessage())
        assert rec.exc_info is None


async def test_health_ready_returns_503_when_dependency_raises_oserror_before_yield(
    test_config: AppConfig, caplog: pytest.LogCaptureFixture
) -> None:
    async def _override_session() -> AsyncIterator[Any]:
        raise OSError(f"connection refused to {LEAKY_DSN}")
        yield  # pragma: no cover

    app = _app(test_config, _override_session)

    with caplog.at_level(logging.WARNING, logger="app.api.v1.health"):
        async with _client(app) as client:
            ready_resp = await client.get("/api/v1/health")
            live_resp = await client.get("/api/v1/health/live")

    _assert_unavailable_envelope(ready_resp)
    assert live_resp.status_code == 200
    assert [rec.getMessage() for rec in _health_records(caplog)] == [
        "health readiness check failed: OSError"
    ]


async def test_health_ready_times_out_within_two_seconds(
    test_config: AppConfig, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = _SessionTracker(_HangingSession())
    app = _app(test_config, tracker)

    with caplog.at_level(logging.WARNING, logger="app.api.v1.health"):
        async with _client(app) as client:
            started = time.monotonic()
            ready_resp = await client.get("/api/v1/health")
            elapsed = time.monotonic() - started
            live_resp = await client.get("/api/v1/health/live")

    _assert_unavailable_envelope(ready_resp)
    assert 1.8 <= elapsed < 3.0
    assert live_resp.status_code == 200
    assert live_resp.json() == {"status": "ok"}
    assert [rec.getMessage() for rec in _health_records(caplog)] == [
        "health readiness check failed: TimeoutError"
    ]

    await asyncio.gather(*health._abandoned_probes, return_exceptions=True)
    assert tracker.closed


async def test_health_ready_deadline_does_not_wait_for_slow_session_cleanup(
    test_config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(health, "HEALTH_CHECK_TIMEOUT_SECONDS", 0.2)
    tracker = _SessionTracker(_HangingSession(), cleanup_delay=1.0)
    app = _app(test_config, tracker)

    async with _client(app) as client:
        started = time.monotonic()
        resp = await client.get("/api/v1/health")
        elapsed = time.monotonic() - started

    _assert_unavailable_envelope(resp)
    assert elapsed < 0.8
    assert not tracker.closed
    assert len(health._abandoned_probes) == 1

    # The cancelled probe still finishes its session cleanup in the background.
    await asyncio.gather(*health._abandoned_probes, return_exceptions=True)
    await asyncio.sleep(0)
    assert tracker.closed
    assert not health._abandoned_probes


# --- Attacks -------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/api/v1/health", "/api/v1/health/live"])
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_health_mutations_are_refused_without_touching_the_database(
    test_config: AppConfig, path: str, method: str
) -> None:
    tracker = _SessionTracker(_FailingSession())

    async with _client(_app(test_config, tracker)) as client:
        no_origin = await client.request(method, path)
        allowed = await client.request(method, path, headers={"Origin": "http://localhost:5173"})

    # The CSRF check answers before routing; from an allowed origin the router answers 405.
    assert (no_origin.status_code, no_origin.json()["error_code"]) == (403, "CSRF_FAILED")
    assert (allowed.status_code, allowed.json()["error_code"]) == (405, "METHOD_NOT_ALLOWED")
    assert not tracker.closed  # the session dependency never ran


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError(f"pool exhausted for {LEAKY_DSN}"),
        ExceptionGroup("probe failed", [OSError(LEAKY_DSN), ValueError(LEAKY_DSN)]),
        KeyError(LEAKY_DSN),
    ],
    ids=["runtime", "group", "key"],
)
async def test_any_probe_failure_is_the_fixed_503_and_logs_only_the_class_name(
    test_config: AppConfig, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    class _Raising:
        async def execute(self, _statement: Any) -> int:
            raise error

    with caplog.at_level(logging.DEBUG):
        async with _client(_app(test_config, _SessionTracker(_Raising()))) as client:
            resp = await client.get("/api/v1/health", headers={"X-Request-ID": "probe-attack-01"})

    _assert_unavailable_envelope(resp, expected_rid="probe-attack-01")
    [record] = [r for r in _health_records(caplog) if r.levelno == logging.WARNING]
    assert record.getMessage() == f"health readiness check failed: {type(error).__name__}"
    assert record.exc_info is None
    _assert_no_leaks(" ".join(str(r.__dict__) for r in _health_records(caplog)))


async def test_query_strings_and_bodies_do_not_change_the_probe_answer(
    test_config: AppConfig,
) -> None:
    async with _client(_app(test_config, _SessionTracker(_HealthySession()))) as client:
        resp = await client.request(
            "GET",
            "/api/v1/health?verbose=1&debug=true&checks=all",
            content=b'{"checks": ["everything"]}',
            headers={"Content-Type": "application/json"},
        )

    assert resp.status_code == 200
    assert resp.json() == READY_OK
    assert resp.headers.get("cache-control") == "no-store"


async def test_concurrent_probes_against_a_hung_database_all_answer_within_the_deadline(
    test_config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(health, "HEALTH_CHECK_TIMEOUT_SECONDS", 0.2)

    async with _client(_app(test_config, _SessionTracker(_HangingSession()))) as client:
        started = time.perf_counter()
        responses = await asyncio.gather(*(client.get("/api/v1/health") for _ in range(10)))
        elapsed = time.perf_counter() - started

    assert [r.status_code for r in responses] == [503] * 10
    assert len({r.json()["request_id"] for r in responses}) == 10
    assert elapsed < 5
