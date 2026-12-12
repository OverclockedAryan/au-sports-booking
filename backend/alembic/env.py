"""Async Alembic environment: targets ``Base.metadata`` with every model from ``app.models``."""

import asyncio
from logging.config import fileConfig
from typing import Any

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

import app.models  # noqa: F401  (registers every table on Base.metadata)
from app.db.base import COMPARE_OPTIONS, Base
from app.db.migration_url import migration_database_url, normalize_async_url

config = context.config

# Programmatic runs (the test fixtures) set configure_logger=False so alembic.ini's logging
# setup does not replace the app's.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

# Used by offline and online runs; COMPARE_OPTIONS is shared with the migration tests.
_CONFIGURE_OPTS: dict[str, Any] = {**COMPARE_OPTIONS, "transaction_per_migration": True}


def _resolve_database_url() -> str:
    """Return ``-x url=...`` when given (the test fixtures), else the URL from the environment."""
    x_url = context.get_x_argument(as_dictionary=True).get("url", "").strip()
    # MIGRATION_DATABASE_URL, else DATABASE_URL outside production (app/db/migration_url.py).
    return normalize_async_url(x_url) if x_url else migration_database_url()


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
        # Keep bound values out of error text, as the app engine does (logging.md).
        hide_parameters=True,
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
