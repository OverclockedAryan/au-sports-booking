"""``python -m app.seed`` arguments and the checks it makes before connecting (#20).

The subprocesses point at an unreachable host, so a run that got as far as connecting would fail
with exit code 1, not the code these tests expect.
"""

import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError

from app.seed import cli
from app.seed.cli import EXIT_ERROR, EXIT_REFUSED, build_parser, describe_failure

BACKEND_DIR = Path(__file__).resolve().parents[2]
OWNER_URL = "postgresql+asyncpg://au_sports_owner:owner-pw-sentinel@db.invalid:5432/au_sports"
APP_URL = "postgresql+asyncpg://au_sports_app:app-pw-sentinel@db.invalid:5432/au_sports"


def _seed(*args: str, **env: str) -> subprocess.CompletedProcess[str]:
    # Explicit (even empty) variables win over any local .env file.
    variables = {
        **os.environ,
        "APP_ENV": "development",
        "LOG_LEVEL": "INFO",
        "MIGRATION_DATABASE_URL": OWNER_URL,
        "DATABASE_URL": APP_URL,
        "ID_CARD_STORAGE_DIR": "/data/id-cards",
        **env,
    }
    return subprocess.run(  # noqa: S603  (fixed interpreter and module; args from the tests)
        [sys.executable, "-m", "app.seed", *args],
        cwd=BACKEND_DIR,
        env=variables,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_dev_is_off_by_default() -> None:
    assert build_parser().parse_args([]).dev is False
    assert build_parser().parse_args(["--dev"]).dev is True


def test_unknown_arguments_are_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        build_parser().parse_args(["--force"])

    assert excinfo.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


def test_dev_seed_is_refused_in_production_before_connecting() -> None:
    result = _seed("--dev", APP_ENV="production")

    assert result.returncode == EXIT_REFUSED == 2, result.stderr
    assert "--dev needs APP_ENV set to development or test (got production)" in result.stdout
    assert "nothing was written" in result.stdout
    assert "pw-sentinel" not in result.stdout + result.stderr


def test_dev_seed_is_refused_when_app_env_is_unset(tmp_path: Path) -> None:
    # APP_ENV defaults to "development"; a server that never set it must not get dev data.
    # Run from an empty directory so no .env file can supply APP_ENV.
    variables = {key: value for key, value in os.environ.items() if key != "APP_ENV"}
    variables.update(
        LOG_LEVEL="INFO",
        MIGRATION_DATABASE_URL=OWNER_URL,
        DATABASE_URL=APP_URL,
        ID_CARD_STORAGE_DIR="/data/id-cards",
        PYTHONPATH=str(BACKEND_DIR),
    )
    result = subprocess.run(
        [sys.executable, "-m", "app.seed", "--dev"],
        cwd=tmp_path,
        env=variables,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == EXIT_REFUSED, result.stdout + result.stderr
    assert "--dev needs APP_ENV set to development or test (got unset)" in result.stdout
    assert "nothing was written" in result.stdout


def test_production_seed_needs_the_owner_url() -> None:
    result = _seed(APP_ENV="production", MIGRATION_DATABASE_URL="")

    assert result.returncode == EXIT_ERROR, result.stderr
    assert "Set MIGRATION_DATABASE_URL (the owner role) before running the seed" in result.stdout
    assert "pw-sentinel" not in result.stdout + result.stderr


def test_dev_seed_needs_an_absolute_storage_dir() -> None:
    result = _seed("--dev", ID_CARD_STORAGE_DIR="relative/id-cards")

    assert result.returncode == EXIT_ERROR, result.stderr
    assert "ID_CARD_STORAGE_DIR must be an absolute path" in result.stdout


def test_invalid_app_env_names_the_variable_not_its_value() -> None:
    result = _seed(APP_ENV="staging-sentinel")

    assert result.returncode == EXIT_ERROR, result.stderr
    assert "invalid configuration: APP_ENV" in result.stdout
    assert "staging-sentinel" not in result.stdout + result.stderr


# --- Database and file errors: type and codes only, never the message ----------------------

SERVER_DETAIL = (
    'duplicate key value violates unique constraint "uq_users_email" '
    "DETAIL: Key (email)=(devseed.student01@ahduni.edu.in) already exists."
)


class _AsyncpgLikeError(Exception):
    """Stands in for asyncpg's error under SQLAlchemy's adapter: message plus codes."""

    def __init__(self, message: str, *, sqlstate: str, constraint: str | None = None) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate
        self.constraint_name = constraint


def _integrity_error() -> IntegrityError:
    orig = _AsyncpgLikeError(SERVER_DETAIL, sqlstate="23505", constraint="uq_users_email")
    return IntegrityError("INSERT INTO users (email) VALUES ($1)", None, orig)


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """main() calls configure_logging(); put the root and uvicorn loggers back afterwards."""
    names = ("", "uvicorn", "uvicorn.error", "uvicorn.access")
    saved = [
        (log, log.handlers[:], log.level, log.propagate, log.disabled)
        for log in (logging.getLogger(name) for name in names)
    ]
    yield
    for log, handlers, level, propagate, disabled in saved:
        log.handlers = handlers
        log.setLevel(level)
        log.propagate = propagate
        log.disabled = disabled


def test_describe_failure_keeps_codes_and_drops_the_message() -> None:
    integrity = describe_failure(_integrity_error())
    operational = describe_failure(
        OperationalError("SELECT 1", None, _AsyncpgLikeError(SERVER_DETAIL, sqlstate="57P01"))
    )
    file_error = describe_failure(OSError(13, "Permission denied", "/data/id-cards/3f/x.webp"))

    assert integrity == "IntegrityError (SQLSTATE 23505, constraint uq_users_email)"
    assert operational == "OperationalError (SQLSTATE 57P01)"
    assert file_error == "PermissionError (errno 13)"
    assert describe_failure(ConnectionRefusedError()) == "ConnectionRefusedError"


@pytest.mark.parametrize(
    "error",
    [
        _integrity_error(),
        OSError(28, "No space left on device", "/data/id-cards/3f/x.webp"),
    ],
    ids=["database", "file"],
)
def test_main_logs_only_the_error_type_and_returns_1(
    error: Exception,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    restore_logging: None,
) -> None:
    for name, value in {
        "APP_ENV": "development",
        "LOG_LEVEL": "INFO",
        "MIGRATION_DATABASE_URL": OWNER_URL,
        "DATABASE_URL": APP_URL,
        "ID_CARD_STORAGE_DIR": "/data/id-cards",
    }.items():
        monkeypatch.setenv(name, value)

    async def failing_run_seed(*_args: object, **_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(cli, "run_seed", failing_run_seed)

    assert cli.main(["--dev"]) == EXIT_ERROR
    output = capsys.readouterr()
    logged = output.out + output.err
    assert f"seed: failed with {type(error).__name__}" in logged
    for leaked in ("devseed.student01", "already exists", "id-cards", "No space", "pw-sentinel"):
        assert leaked not in logged
    assert "Traceback" not in logged


def test_an_unreachable_database_is_reported_without_a_traceback() -> None:
    # Port 1 on the loopback address refuses connections at once.
    result = _seed(MIGRATION_DATABASE_URL="postgresql+asyncpg://u:pw-sentinel@127.0.0.1:1/x")

    assert result.returncode == EXIT_ERROR, result.stdout + result.stderr
    assert "seed: failed with" in result.stdout
    assert "Traceback" not in result.stdout + result.stderr
    assert "pw-sentinel" not in result.stdout + result.stderr
