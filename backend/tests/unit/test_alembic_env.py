"""Which database URL Alembic uses (#11), checked in offline mode so no database is needed."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2]
OWNER_URL = "postgresql+asyncpg://au_sports_owner:owner-pw-sentinel@db.invalid:5432/au_sports"
APP_URL = "postgresql+asyncpg://au_sports_app:app-pw-sentinel@db.invalid:5432/au_sports"
# make_url() rejects this, so a run that succeeds with it as DATABASE_URL never read it.
UNUSABLE_URL = "not a database url"


def _alembic_offline(
    app_env: str, *, migration_url: str, database_url: str
) -> subprocess.CompletedProcess[str]:
    # Explicit (even empty) variables win over any local .env file.
    env = {
        **os.environ,
        "APP_ENV": app_env,
        "MIGRATION_DATABASE_URL": migration_url,
        "DATABASE_URL": database_url,
    }
    return subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_production_migrates_with_migration_database_url() -> None:
    result = _alembic_offline("production", migration_url=OWNER_URL, database_url=UNUSABLE_URL)

    assert result.returncode == 0, result.stderr


def test_production_never_falls_back_to_database_url() -> None:
    result = _alembic_offline("production", migration_url="", database_url=APP_URL)

    assert result.returncode != 0
    assert "MIGRATION_DATABASE_URL" in result.stderr
    assert "app-pw-sentinel" not in result.stdout + result.stderr


@pytest.mark.parametrize("app_env", ["development", "test"])
def test_falls_back_to_database_url_outside_production(app_env: str) -> None:
    result = _alembic_offline(app_env, migration_url="", database_url=APP_URL)

    assert result.returncode == 0, result.stderr


def test_without_any_url_names_the_variables() -> None:
    result = _alembic_offline("development", migration_url="", database_url="")

    assert result.returncode != 0
    assert "MIGRATION_DATABASE_URL or DATABASE_URL" in result.stderr
