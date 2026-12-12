"""``python -m app.seed [--dev]``: the idempotent seed run by the one-shot ``migrate`` service.

Connects like Alembic, as the owner role (``MIGRATION_DATABASE_URL``; ``DATABASE_URL`` only outside
production, ``app/db/migration_url.py``), not through ``AppConfig``. Everything runs in one
transaction under an advisory lock, so two runs at once cannot both insert. Logs counts only.

Exit codes: 0 done (also when there was nothing to do), 1 configuration, database or file error,
2 usage error, including ``--dev`` unless ``APP_ENV`` is explicitly set to ``development`` or
``test`` (refused before connecting, so an unset ``APP_ENV`` on a server never gets dev data).

A database or file error is logged as its type and codes only (SQLSTATE, constraint name, errno),
never its message: asyncpg's text includes the server's DETAIL, which can quote a whole row
(emails, names), and a file error names the photo path.
"""

import argparse
import asyncio
import logging
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Final

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.logging import configure_logging
from app.core.time import now_ist
from app.db.errors import constraint_name
from app.db.migration_url import MigrationEnv, migration_database_url
from app.seed.base import BaseSeedResult, seed_base
from app.seed.dev import DevSeedResult, remove_files, seed_dev

logger = logging.getLogger("app.seed")

EXIT_OK: Final = 0
EXIT_ERROR: Final = 1
EXIT_REFUSED: Final = 2
# The only APP_ENV values --dev runs with; the variable must also be set explicitly.
DEV_SEED_ENVS: Final = frozenset({"development", "test"})

# pg_advisory_xact_lock key for the seed ("seed" in hex digits); released at commit or rollback.
SEED_LOCK_KEY: Final = 0x5EED
_LOCK = text("SELECT pg_advisory_xact_lock(:key)")


class SeedEnv(MigrationEnv):
    """``MigrationEnv`` plus what the seed itself needs; same files and precedence."""

    LOG_LEVEL: str = "INFO"
    # Only the dev seed writes here (placeholder ID photos).
    ID_CARD_STORAGE_DIR: Path = Path("/data/id-cards")


def build_parser() -> argparse.ArgumentParser:
    """Command-line options of ``python -m app.seed``."""
    parser = argparse.ArgumentParser(
        prog="python -m app.seed",
        description=(
            "Create the settings row and placeholder sports and courts if missing. Safe to re-run."
        ),
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help=(
            "also add sample programmes, staff, students, bookings and blocks "
            "(local development only; needs APP_ENV explicitly set to development or test)"
        ),
    )
    return parser


def _is_absolute(path: Path) -> bool:
    # Same rule as AppConfig: POSIX-style absolute paths also count on Windows hosts.
    return path.is_absolute() or path.as_posix().startswith("/")


def _log_base(result: BaseSeedResult) -> None:
    if not result.changed:
        logger.info("base seed: nothing to do")
        return
    logger.info(
        "base seed: created %d settings row, %d sports, %d courts",
        int(result.settings_created),
        result.sports_created,
        result.courts_created,
    )


def _log_dev(result: DevSeedResult) -> None:
    if not result.changed:
        logger.info("dev seed: nothing to do")
        return
    logger.info(
        "dev seed: created %d programmes, %d staff, %d students, %d ID photos, %d blocks, "
        "%d bookings, %d audit rows",
        result.programs_created,
        result.staff_created,
        result.students_created,
        result.photos_written,
        result.blocks_created,
        result.bookings_created,
        result.audit_logs_created,
    )


async def run_seed(url: str, *, dev: bool, storage_dir: Path, now: datetime) -> None:
    """Run the base seed (and the dev seed) in one transaction and commit."""
    # hide_parameters keeps bound values out of SQLAlchemy's error text, but the server's DETAIL
    # can still quote row values, so main() never logs an error's message.
    engine = create_async_engine(url, poolclass=NullPool, hide_parameters=True)
    written: list[Path] = []
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            try:
                async with session.begin():
                    await session.execute(_LOCK, {"key": SEED_LOCK_KEY})
                    base = await seed_base(session)
                    dev_result = await seed_dev(session, storage_dir, now) if dev else None
                    if dev_result is not None:
                        written = dev_result.written_files
            except BaseException:
                # The commit failed: the rows are gone, so remove the photos they pointed to.
                remove_files(written)
                raise
        _log_base(base)
        if dev_result is not None:
            _log_dev(dev_result)
    finally:
        await engine.dispose()


def describe_failure(exc: SQLAlchemyError | OSError) -> str:
    """The error's type and codes, never its message (which can hold emails or photo paths)."""
    parts: list[str] = []
    if isinstance(exc, DBAPIError):
        sqlstate = getattr(exc.orig, "sqlstate", None)
        if isinstance(sqlstate, str) and sqlstate:
            parts.append(f"SQLSTATE {sqlstate}")
        if isinstance(exc, IntegrityError) and (name := constraint_name(exc)):
            parts.append(f"constraint {name}")
    elif isinstance(exc, OSError) and exc.errno is not None:
        parts.append(f"errno {exc.errno}")
    return f"{type(exc).__name__} ({', '.join(parts)})" if parts else type(exc).__name__


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments, check the environment, then seed; return the exit code."""
    args = build_parser().parse_args(argv)
    try:
        env = SeedEnv()
    except ValidationError as exc:
        configure_logging("INFO")
        names = sorted({".".join(str(part) for part in error["loc"]) for error in exc.errors()})
        logger.error("seed: invalid configuration: %s", ", ".join(names))
        return EXIT_ERROR
    configure_logging(env.LOG_LEVEL)

    # Checked before connecting: production never gets dev accounts, and nothing is written.
    # APP_ENV defaults to "development", so the default alone is not enough: a server with
    # APP_ENV unset must not get dev data either.
    app_env_set = "APP_ENV" in env.model_fields_set
    if args.dev and not (app_env_set and env.APP_ENV in DEV_SEED_ENVS):
        logger.error(
            "seed: --dev needs APP_ENV set to development or test (got %s); nothing was written",
            env.APP_ENV if app_env_set else "unset",
        )
        return EXIT_REFUSED
    if args.dev and not _is_absolute(env.ID_CARD_STORAGE_DIR):
        logger.error("seed: ID_CARD_STORAGE_DIR must be an absolute path")
        return EXIT_ERROR
    try:
        url = migration_database_url(env, purpose="running the seed")
    except RuntimeError as exc:
        logger.error("seed: %s", exc)
        return EXIT_ERROR

    try:
        asyncio.run(run_seed(url, dev=args.dev, storage_dir=env.ID_CARD_STORAGE_DIR, now=now_ist()))
    except (SQLAlchemyError, OSError) as exc:
        logger.error("seed: failed with %s", describe_failure(exc))
        return EXIT_ERROR
    return EXIT_OK
