"""The owner-role URL rule shared by Alembic and the seed (#11, #20); no database needed."""

import pytest
from pydantic import SecretStr

from app.db.migration_url import MigrationEnv, migration_database_url, normalize_async_url

OWNER_URL = "postgresql+asyncpg://au_sports_owner:owner-pw-sentinel@db:5432/au_sports"
APP_URL = "postgresql+asyncpg://au_sports_app:app-pw-sentinel@db:5432/au_sports"


def _env(app_env: str, *, migration_url: str | None, database_url: str | None) -> MigrationEnv:
    return MigrationEnv(
        _env_file=None,
        APP_ENV=app_env,
        MIGRATION_DATABASE_URL=SecretStr(migration_url) if migration_url is not None else None,
        DATABASE_URL=SecretStr(database_url) if database_url is not None else None,
    )


@pytest.mark.parametrize("app_env", ["development", "test", "production"])
def test_the_owner_url_wins_in_every_environment(app_env: str) -> None:
    env = _env(app_env, migration_url=f"  {OWNER_URL} ", database_url=APP_URL)

    assert migration_database_url(env) == OWNER_URL


@pytest.mark.parametrize("app_env", ["development", "test"])
@pytest.mark.parametrize("migration_url", [None, "", "   "])
def test_falls_back_to_database_url_outside_production(
    app_env: str, migration_url: str | None
) -> None:
    env = _env(app_env, migration_url=migration_url, database_url=APP_URL)

    assert migration_database_url(env) == APP_URL


def test_production_never_falls_back_to_database_url() -> None:
    env = _env("production", migration_url="", database_url=APP_URL)

    with pytest.raises(RuntimeError, match="MIGRATION_DATABASE_URL") as excinfo:
        migration_database_url(env, purpose="running the seed")
    assert "before running the seed with APP_ENV=production" in str(excinfo.value)
    assert "app-pw-sentinel" not in str(excinfo.value)


def test_without_any_url_names_both_variables() -> None:
    env = _env("development", migration_url=None, database_url=None)

    with pytest.raises(RuntimeError, match="MIGRATION_DATABASE_URL or DATABASE_URL"):
        migration_database_url(env)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgres://u:p@h/d", "postgresql+asyncpg://u:p@h/d"),
        ("postgresql://u:p@h/d", "postgresql+asyncpg://u:p@h/d"),
        ("postgresql+asyncpg://u:p@h/d", "postgresql+asyncpg://u:p@h/d"),
    ],
)
def test_plain_postgres_urls_use_asyncpg(url: str, expected: str) -> None:
    assert normalize_async_url(url) == expected
    env = _env("development", migration_url=url, database_url=None)
    assert migration_database_url(env) == expected
