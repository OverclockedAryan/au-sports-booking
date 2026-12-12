"""Async Alembic environment: targets ``Base.metadata`` with every model from ``app.models``."""

import asyncio
from logging.config import fileConfig
from typing import Any, Literal

from alembic import context
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

import app.models  # noqa: F401  (registers every table on Base.metadata)
from app.db.base import COMPARE_OPTIONS, Base

config = context.config

# Programmatic runs (the test fixtures) set configure_logger=False so alembic.ini's logging
# setup does not replace the app's.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# Used by offline and online runs; COMPARE_OPTIONS is shared with the migration tests.
_CONFIGURE_OPTS: dict[str, Any] = {**COMPARE_OPTIONS, "transaction_per_migration": True}


class _MigrationEnv(BaseSettings):
    model_config = SettingsConfigDict(
        # Same files as AppConfig: the repo-root .env (copied from .env.example), then backend/.env.
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    APP_ENV: Literal["development", "test", "production"] = "development"
    MIGRATION_DATABASE_URL: SecretStr | None = None
    DATABASE_URL: SecretStr | None = None


def _normalize_async_url(url: str) -> str:
    if url.startswith("postgres://"):
        return f"postgresql+asyncpg://{url.removeprefix('postgres://')}"
    if url.startswith("postgresql://"):
        return f"postgresql+asyncpg://{url.removeprefix('postgresql://')}"
    return url


def _get_database_url() -> str:
    """Return the owner-role URL; only outside production may Alembic fall back to DATABASE_URL."""
    env = _MigrationEnv()
    migration_url = (
        env.MIGRATION_DATABASE_URL.get_secret_value().strip()
        if env.MIGRATION_DATABASE_URL is not None
        else ""
    )
    if migration_url:
        return _normalize_async_url(migration_url)
    if env.APP_ENV == "production":
        # The production DATABASE_URL is the least-privilege app role, which cannot run DDL.
        raise RuntimeError(
            "Set MIGRATION_DATABASE_URL (the owner role) before running Alembic migrations "
            "with APP_ENV=production."
        )
    app_url = env.DATABASE_URL.get_secret_value().strip() if env.DATABASE_URL is not None else ""
    if not app_url:
        raise RuntimeError(
            "Set MIGRATION_DATABASE_URL or DATABASE_URL before running Alembic migrations."
        )
    return _normalize_async_url(app_url)


def _resolve_database_url() -> str:
    """Return ``-x url=...`` when given (the test fixtures), else the URL from the environment."""
    x_url = context.get_x_argument(as_dictionary=True).get("url", "").strip()
    return _normalize_async_url(x_url) if x_url else _get_database_url()


def run_migrations_offline() -> None:
    """Run migrations in offline mode."""
    context.configure(
        url=_resolve_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        **_CONFIGURE_OPTS,
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """Run migrations against an active synchronous connection wrapper."""
    context.configure(connection=connection, target_metadata=target_metadata, **_CONFIGURE_OPTS)

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Create an async engine from the resolved URL and run migrations."""
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _resolve_database_url()

    connectable = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in online mode."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
