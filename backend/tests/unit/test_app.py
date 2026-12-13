"""Unit tests for the FastAPI application factory, CORS, lifespan, and OpenAPI visibility."""

from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import AppConfig
from app.main import create_app
from tests.conftest import TEST_DATABASE_URL, make_prod_config, make_test_config


async def test_create_app_accepts_injected_config(test_config: AppConfig) -> None:
    app = create_app(test_config)

    assert app.title == "AU Sports Booking API"
    assert app.state.config is test_config


async def test_openapi_and_docs_enabled_in_development() -> None:
    app = create_app(make_test_config(APP_ENV="development"))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        openapi_resp = await client.get("/api/v1/openapi.json")
        docs_resp = await client.get("/api/v1/docs")

    assert openapi_resp.status_code == 200
    assert openapi_resp.json()["info"]["title"] == "AU Sports Booking API"
    assert docs_resp.status_code == 200


@pytest.mark.parametrize("path", ["/api/v1/openapi.json", "/api/v1/docs", "/redoc"])
async def test_openapi_and_docs_disabled_in_production(path: str) -> None:
    app = create_app(make_prod_config())

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get(path)

    assert resp.status_code == 404


async def test_cors_preflight_allows_configured_origin(test_config: AppConfig) -> None:
    app = create_app(test_config)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.options(
            "/api/v1/openapi.json",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type, X-CSRF-Token, X-Request-ID",
            },
        )

    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert resp.headers.get("access-control-allow-credentials") == "true"
    allowed_methods = {
        m.strip() for m in resp.headers.get("access-control-allow-methods", "").split(",")
    }
    assert {"GET", "POST", "PATCH", "DELETE"}.issubset(allowed_methods)
    allowed_headers = {
        h.strip().lower() for h in resp.headers.get("access-control-allow-headers", "").split(",")
    }
    assert {"content-type", "x-csrf-token", "x-request-id"}.issubset(allowed_headers)
    assert resp.headers.get("access-control-max-age") == "600"


async def test_cors_preflight_blocks_disallowed_origin(test_config: AppConfig) -> None:
    app = create_app(test_config)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.options(
            "/api/v1/openapi.json",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "GET",
            },
        )

    assert "access-control-allow-origin" not in resp.headers


async def test_cors_exposes_request_id_header(test_config: AppConfig) -> None:
    app = create_app(test_config)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get(
            "/api/v1/openapi.json",
            headers={"Origin": "http://localhost:5173"},
        )

    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert "X-Request-ID" in resp.headers.get("access-control-expose-headers", "")


async def test_lifespan_creates_and_disposes_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    disposed = False

    class _FakeEngine:
        async def dispose(self) -> None:
            nonlocal disposed
            disposed = True

    fake_engine = _FakeEngine()
    fake_factory = object()
    captured_urls: list[str] = []

    def _fake_create_engine(url: str) -> _FakeEngine:
        captured_urls.append(url)
        return fake_engine

    def _fake_create_session_factory(engine: _FakeEngine) -> object:
        assert engine is fake_engine
        return fake_factory

    monkeypatch.setattr("app.main.create_engine", _fake_create_engine)
    monkeypatch.setattr("app.main.create_session_factory", _fake_create_session_factory)

    app = create_app(make_test_config(DATABASE_URL=SecretStr(TEST_DATABASE_URL)))

    async with app.router.lifespan_context(app):
        assert captured_urls == [TEST_DATABASE_URL]
        assert app.state.engine is fake_engine
        assert app.state.session_factory is fake_factory
        assert not disposed

    assert disposed


def test_module_level_app_is_built_lazily_once(
    monkeypatch: pytest.MonkeyPatch, test_config: AppConfig
) -> None:
    import app.main as main_module

    calls: list[AppConfig] = []

    def _fake_get_config() -> AppConfig:
        calls.append(test_config)
        return test_config

    monkeypatch.setattr(main_module, "get_config", _fake_get_config)
    main_module._default_app.cache_clear()
    try:
        first = main_module.app
        assert first is main_module.app
        assert first.state.config is test_config
        assert len(calls) == 1
    finally:
        main_module._default_app.cache_clear()

    with pytest.raises(AttributeError):
        _ = main_module.not_an_attribute


async def test_create_app_applies_case_insensitive_debug_log_level(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app(make_test_config(LOG_LEVEL="debug"))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/api/v1/health/live")

    assert resp.status_code == 200
    out = capsys.readouterr().out
    assert "health liveness check ok" in out


async def test_lifespan_startup_log_includes_unmasked_smtp_from(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class _FakeEngine:
        async def dispose(self) -> None:
            return None

    monkeypatch.setattr("app.main.create_engine", lambda _url: _FakeEngine())
    monkeypatch.setattr("app.main.create_session_factory", lambda _engine: object())

    cfg = make_test_config(LOG_LEVEL="info")
    app = create_app(cfg)

    async with app.router.lifespan_context(app):
        pass

    out = capsys.readouterr().out
    assert cfg.SMTP_FROM in out
    assert cfg.DATABASE_URL.get_secret_value() not in out


# --- Startup checks and CORS/CSRF ordering under attack ---------------------------------------


class _NoEngine:
    async def dispose(self) -> None:
        return None


async def test_startup_skips_the_super_admin_check_when_the_list_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[bool] = []

    def _factory() -> object:
        opened.append(True)
        raise AssertionError("no session may be opened")

    monkeypatch.setattr("app.main.create_engine", lambda _url: _NoEngine())
    monkeypatch.setattr("app.main.create_session_factory", lambda _engine: _factory)
    app = create_app(make_test_config(SUPER_ADMIN_EMAILS="boss@ahduni.edu.in"))

    async with app.router.lifespan_context(app):
        pass

    assert opened == []


async def test_a_failing_startup_check_logs_the_error_type_only_and_the_api_still_starts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db_password = "pw-never-in-logs-123"  # noqa: S105
    jwt_secret = "jwt-secret-never-in-logs-0123456789abcdef"  # noqa: S105
    dsn = f"postgresql+asyncpg://app:{db_password}@db:5432/au_sports"

    def _factory() -> object:
        raise ConnectionRefusedError(f"could not connect to {dsn}")

    monkeypatch.setattr("app.main.create_engine", lambda _url: _NoEngine())
    monkeypatch.setattr("app.main.create_session_factory", lambda _engine: _factory)
    app = create_app(
        make_test_config(DATABASE_URL=SecretStr(dsn), JWT_SECRET=SecretStr(jwt_secret))
    )

    async with app.router.lifespan_context(app):
        started = True

    assert started
    out = capsys.readouterr().out
    assert "Could not check for a super_admin at startup (ConnectionRefusedError)" in out
    for secret in (db_password, jwt_secret, dsn):
        assert secret not in out


async def test_startup_refuses_an_id_card_dir_that_is_a_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    not_a_dir = tmp_path / "id-cards"
    not_a_dir.write_bytes(b"")
    monkeypatch.setattr("app.main.create_engine", lambda _url: _NoEngine())
    app = create_app(make_test_config(ID_CARD_STORAGE_DIR=not_a_dir))

    with pytest.raises(RuntimeError, match="ID_CARD_STORAGE_DIR"):
        async with app.router.lifespan_context(app):
            pass


def _preflight(origin: str, method: str, headers: str = "Content-Type") -> dict[str, str]:
    return {
        "Origin": origin,
        "Access-Control-Request-Method": method,
        "Access-Control-Request-Headers": headers,
    }


@pytest.mark.parametrize(
    "headers",
    [
        _preflight("https://evil.example", "DELETE"),
        _preflight("null", "POST"),
        _preflight("http://localhost:5173", "PUT"),
        _preflight("http://localhost:5173", "POST", "Content-Type, X-Evil"),
        _preflight("http://localhost:5173", "POST", "Cookie"),
    ],
    ids=["evil-origin", "null-origin", "method-not-allowed", "header-not-allowed", "cookie-header"],
)
async def test_a_refused_preflight_never_reaches_a_route_or_grants_access(
    test_config: AppConfig, headers: dict[str, str]
) -> None:
    calls: list[str] = []
    app = create_app(test_config)

    @app.api_route("/api/v1/_test/target", methods=["OPTIONS", "POST", "PUT", "DELETE"])
    async def _target() -> dict[str, bool]:
        calls.append("target")
        return {"ok": True}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp = await client.options("/api/v1/_test/target", headers=headers)

    assert resp.status_code == 400
    assert calls == []
    assert resp.headers.get("access-control-allow-origin") in {None, headers["Origin"]}
    assert "x-request-id" in resp.headers
    if headers["Origin"] != "http://localhost:5173":
        assert "access-control-allow-origin" not in resp.headers


async def test_a_cross_origin_read_gets_no_cors_grant(test_config: AppConfig) -> None:
    app = create_app(test_config)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        resp = await client.get("/api/v1/health/live", headers={"Origin": "https://evil.example"})

    assert resp.status_code == 200  # a simple GET is answered; the browser hides it
    # Without Access-Control-Allow-Origin the browser hides the body (allow-credentials alone,
    # which Starlette always adds, grants nothing).
    assert "access-control-allow-origin" not in resp.headers
