"""Which database URL Alembic and the seed connect with (#11, #20).

Both run as the owner role through ``MIGRATION_DATABASE_URL``, which the one-shot ``migrate``
service receives and ``api`` / ``worker`` never do. Outside production they may fall back to
``DATABASE_URL`` (local tools and tests); in production the fallback would be the least-privilege
app role, which cannot run DDL, so it is refused.

Not ``AppConfig``: that needs ``JWT_SECRET`` and the other API settings, which ``migrate`` does not
get. Error messages name variables, never their values.
"""

from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class MigrationEnv(BaseSettings):
    """The variables Alembic and the seed read; real environment variables win over the files."""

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


def normalize_async_url(url: str) -> str:
    """Use the asyncpg driver for plain ``postgres://`` and ``postgresql://`` URLs."""
    if url.startswith("postgres://"):
        return f"postgresql+asyncpg://{url.removeprefix('postgres://')}"
    if url.startswith("postgresql://"):
        return f"postgresql+asyncpg://{url.removeprefix('postgresql://')}"
    return url


def _secret_text(value: SecretStr | None) -> str:
    return value.get_secret_value().strip() if value is not None else ""


def migration_database_url(
    env: MigrationEnv | None = None, *, purpose: str = "running Alembic migrations"
) -> str:
    """Return the owner-role URL; only outside production fall back to ``DATABASE_URL``.

    ``purpose`` completes the error messages ("before <purpose>"). Raises ``RuntimeError`` when
    no usable URL is set.
    """
    env = env if env is not None else MigrationEnv()
    migration_url = _secret_text(env.MIGRATION_DATABASE_URL)
    if migration_url:
        return normalize_async_url(migration_url)
    if env.APP_ENV == "production":
        # The production DATABASE_URL is the least-privilege app role, which cannot run DDL.
        raise RuntimeError(
            f"Set MIGRATION_DATABASE_URL (the owner role) before {purpose} with APP_ENV=production."
        )
    app_url = _secret_text(env.DATABASE_URL)
    if not app_url:
        raise RuntimeError(f"Set MIGRATION_DATABASE_URL or DATABASE_URL before {purpose}.")
    return normalize_async_url(app_url)
