"""FastAPI application factory and module-level ASGI entrypoint."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import cache

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.auth.permissions import assert_admin_routes_protected
from app.core.config import AppConfig, get_config
from app.core.errors import UnhandledExceptionMiddleware, register_exception_handlers
from app.core.logging import AccessLogMiddleware, configure_logging
from app.core.request_id import RequestIdMiddleware
from app.db.session import create_engine, create_session_factory
from app.middleware.csrf import CsrfMiddleware

logger = logging.getLogger(__name__)


def create_app(config: AppConfig | None = None) -> FastAPI:
    """Build and configure the FastAPI application instance."""
    resolved_config = config if config is not None else get_config()
    configure_logging(resolved_config.LOG_LEVEL)
    is_production = resolved_config.APP_ENV == "production"

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        # Again at startup, for routes added after create_app() returned.
        assert_admin_routes_protected(application.routes)
        application.state.config = resolved_config
        logger.info(
            "Starting AU Sports Booking API with config: %s",
            resolved_config.safe_summary(),
        )

        db_url = resolved_config.DATABASE_URL.get_secret_value()
        engine = create_engine(db_url)
        application.state.engine = engine
        application.state.session_factory = create_session_factory(engine)

        try:
            yield
        finally:
            await engine.dispose()

    application = FastAPI(
        title="AU Sports Booking API",
        openapi_url=None if is_production else "/api/v1/openapi.json",
        docs_url=None if is_production else "/api/v1/docs",
        redoc_url=None,
        lifespan=lifespan,
    )
    application.state.config = resolved_config
    register_exception_handlers(application)

    # Starlette runs middleware LIFO (last added = outermost), so add them innermost first.
    # Request order, outermost first:
    #   RequestIdMiddleware -> AccessLogMiddleware -> [security headers, #31] -> CORSMiddleware
    #   -> UnhandledExceptionMiddleware -> CsrfMiddleware -> routes
    # CORS stays outside CSRF: preflights never reach the CSRF check, and a CSRF 403 still gets
    # CORS headers for an allowed origin (so the SPA can read the error envelope).
    # UnhandledExceptionMiddleware sits inside CORS (so a 500 envelope gets CORS headers too) and
    # outside CSRF (so even a failure in the CSRF check becomes the generic 500 envelope).
    application.add_middleware(CsrfMiddleware, config=resolved_config)
    application.add_middleware(UnhandledExceptionMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_config.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "X-CSRF-Token", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
        max_age=600,
    )
    # The security headers middleware (#31) is added here: inside the access log, outside CORS.
    application.add_middleware(AccessLogMiddleware)
    application.add_middleware(RequestIdMiddleware)

    application.include_router(api_router, prefix="/api/v1")
    # Deny by default: refuse to build an app with an /api/v1/admin route that declares no
    # require_permission(...) dependency (permissions.md §4).
    assert_admin_routes_protected(application.routes)
    return application


@cache
def _default_app() -> FastAPI:
    """Build the process-wide app once, from environment configuration."""
    return create_app()


def __getattr__(name: str) -> FastAPI:
    """Lazily create the ASGI app for `uvicorn app.main:app` without breaking test imports.

    Importing `create_app` must not require a valid environment, so `app` is built on first
    access (PEP 562) and cached, so every access returns the same instance.
    """
    if name == "app":
        return _default_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
