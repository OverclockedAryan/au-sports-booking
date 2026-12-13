"""Typed application configuration loaded from environment variables."""

from email.utils import parseaddr
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import SplitResult, parse_qsl, unquote, urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_AU_EMAIL_DOMAIN = "@ahduni.edu.in"
_GOOGLE_CLIENT_ID_SUFFIX = ".apps.googleusercontent.com"
_PLACEHOLDER_MARKERS = ("change_me", "change-me", "changeme", "replace_me")
_MIN_JWT_SECRET_CHARS = 32
# Session lifetime bounds: at least 5 minutes, at most 30 days (no sliding refresh in V1).
_MIN_JWT_EXPIRE_MINUTES = 5
_MAX_JWT_EXPIRE_MINUTES = 43200


def _parse_csv_list(value: object) -> list[str]:
    """Split a comma-separated string (or pass through a list) into trimmed items."""
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    raise ValueError("Expected a comma-separated string or list of strings.")


def _validate_url_port(parsed: SplitResult, error_message: str) -> None:
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(error_message) from exc
    if port == 0:
        raise ValueError(error_message)


def _validate_postgres_asyncpg_url(secret: SecretStr, var_name: str) -> SecretStr:
    raw = secret.get_secret_value().strip()
    if not raw.startswith("postgresql+asyncpg://"):
        raise ValueError(f"{var_name} must use the postgresql+asyncpg:// scheme.")
    parsed = urlsplit(raw)
    if not parsed.hostname or not parsed.path or parsed.path == "/":
        raise ValueError(f"{var_name} must include a host and database name.")
    _validate_url_port(parsed, f"{var_name} must include a valid port number.")
    return SecretStr(raw)


def _extract_pg_role(raw_url: str) -> str | None:
    """Return the effective PostgreSQL role (`?user=` overrides netloc userinfo in asyncpg)."""
    parsed = urlsplit(raw_url)
    query_params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if "user" in query_params:
        query_user = query_params["user"].strip()
        return query_user or None
    return unquote(parsed.username) if parsed.username else None


def _has_shared_or_missing_db_role(db_raw: str, mig_raw: str) -> bool:
    """Return True if either DSN lacks an explicit role or both resolve to the same role."""
    if db_raw == mig_raw:
        return True
    db_role = _extract_pg_role(db_raw)
    mig_role = _extract_pg_role(mig_raw)
    if db_role is None or mig_role is None:
        return True
    return db_role == mig_role


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _validate_origin(origin: str, *, require_https: bool) -> None:
    if origin == "*" or "*" in origin:
        raise ValueError("CORS_ORIGINS must not contain wildcards ('*').")
    parsed = urlsplit(origin)
    allowed_schemes = ("https",) if require_https else ("http", "https")
    if parsed.scheme not in allowed_schemes:
        if require_https:
            raise ValueError("CORS_ORIGINS entries must use https:// in production.")
        raise ValueError("CORS_ORIGINS entries must use http:// or https://.")
    if (
        not parsed.hostname
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("CORS_ORIGINS entries must be exact scheme://host[:port] values.")
    # Accessing parsed.port validates the port is numeric and in 0..65535; 0 is not usable.
    _validate_url_port(parsed, "CORS_ORIGINS entries must have a valid port number.")
    if origin != f"{parsed.scheme}://{parsed.netloc}":
        raise ValueError("CORS_ORIGINS entries must be exact scheme://host[:port] values.")
    # Browsers always send a lowercase Origin, so a mixed-case entry would silently never match.
    if origin != origin.lower():
        raise ValueError("CORS_ORIGINS entries must be lowercase.")
    # Browsers also leave the scheme's default port out of Origin, so ":443" / ":80" never matches.
    if parsed.port == _DEFAULT_PORTS[parsed.scheme]:
        raise ValueError("CORS_ORIGINS entries must leave out the default port (:443 or :80).")


def _is_valid_email_address(address: str) -> bool:
    if not address or any(ch.isspace() for ch in address):
        return False
    parts = address.split("@")
    if len(parts) != 2:
        return False
    local, domain = parts
    if not local or not domain or "." not in domain:
        return False
    return not (domain.startswith(".") or domain.endswith(".") or ".." in domain)


_SMTP_IMPLICIT_TLS_PORT = 465
_SMTP_PLAIN_GREETING_PORTS = frozenset({25, 587})


class AppConfig(BaseSettings):
    """Typed, fail-fast application configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
        hide_input_in_errors=True,
    )

    APP_ENV: Literal["development", "test", "production"] = "development"
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    DATABASE_URL: SecretStr
    MIGRATION_DATABASE_URL: SecretStr | None = None

    GOOGLE_CLIENT_ID: str = ""
    JWT_SECRET: SecretStr
    JWT_EXPIRE_MINUTES: int = Field(
        default=10080, ge=_MIN_JWT_EXPIRE_MINUTES, le=_MAX_JWT_EXPIRE_MINUTES
    )
    COOKIE_SECURE: bool = False

    SUPER_ADMIN_EMAILS: Annotated[list[str], NoDecode] = Field(default_factory=list)
    CORS_ORIGINS: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:5173", "http://localhost:8080"]
    )
    ID_CARD_STORAGE_DIR: Path = Path("/data/id-cards")

    SMTP_HOST: str = "mailpit"
    SMTP_PORT: int = Field(default=1025, ge=1, le=65535)
    SMTP_USERNAME: str | None = None
    SMTP_PASSWORD: SecretStr | None = None
    SMTP_FROM: str = "AU Sports <sports-noreply@ahduni.edu.in>"
    SMTP_REPLY_TO: str | None = None
    SMTP_SECURITY: Literal["starttls", "ssl", "none"] = "none"

    EMAIL_MAX_PER_MINUTE: int = Field(default=20, ge=1)
    # Default 400: the temporary team mailbox is a consumer Gmail account (~500/day, #145).
    EMAIL_DAILY_LIMIT: int = Field(default=400, ge=1)
    EMAIL_MAX_ATTEMPTS: int = Field(default=8, ge=1)
    EMAIL_POLL_INTERVAL_SECONDS: int = Field(default=5, ge=1)
    EMAIL_BATCH_SIZE: int = Field(default=10, ge=1)
    EMAIL_BACKOFF_BASE_SECONDS: int = Field(default=30, ge=1)
    EMAIL_BACKOFF_MAX_SECONDS: int = Field(default=3600, ge=1)
    EMAIL_QUOTA_PAUSE_SECONDS: int = Field(default=3600, ge=1)

    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("MIGRATION_DATABASE_URL", "SMTP_PASSWORD", mode="before")
    @classmethod
    def _empty_secret_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        if isinstance(value, SecretStr) and not value.get_secret_value().strip():
            return None
        return value

    @field_validator("SMTP_USERNAME", "SMTP_REPLY_TO", mode="before")
    @classmethod
    def _empty_str_to_none(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("GOOGLE_CLIENT_ID")
    @classmethod
    def _strip_google_client_id(cls, value: str) -> str:
        return value.strip()

    @field_validator("DATABASE_URL")
    @classmethod
    def _validate_database_url(cls, value: SecretStr) -> SecretStr:
        return _validate_postgres_asyncpg_url(value, "DATABASE_URL")

    @field_validator("MIGRATION_DATABASE_URL")
    @classmethod
    def _validate_migration_database_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        return _validate_postgres_asyncpg_url(value, "MIGRATION_DATABASE_URL")

    @field_validator("JWT_SECRET")
    @classmethod
    def _validate_jwt_secret_non_empty(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("JWT_SECRET must not be empty.")
        return value

    @field_validator("SUPER_ADMIN_EMAILS", mode="before")
    @classmethod
    def _parse_super_admin_emails(cls, value: object) -> list[str]:
        items = _parse_csv_list(value)
        normalized: list[str] = []
        for item in items:
            email = item.lower()
            if not _is_valid_email_address(email) or not email.endswith(_AU_EMAIL_DOMAIN):
                raise ValueError(
                    "SUPER_ADMIN_EMAILS entries must be valid @ahduni.edu.in addresses."
                )
            if email not in normalized:
                normalized.append(email)
        return normalized

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: object) -> list[str]:
        items = _parse_csv_list(value)
        if not items:
            # The Origin check on mutations uses this list, so empty would refuse every write.
            raise ValueError("CORS_ORIGINS must list at least one origin.")
        for origin in items:
            _validate_origin(origin, require_https=False)
        return items

    @field_validator("ID_CARD_STORAGE_DIR")
    @classmethod
    def _validate_storage_dir_absolute(cls, value: Path) -> Path:
        # Support POSIX absolute paths (e.g. /data/id-cards) on both Linux and Windows dev hosts.
        if not (value.is_absolute() or value.as_posix().startswith("/")):
            raise ValueError("ID_CARD_STORAGE_DIR must be an absolute path.")
        return value

    @field_validator("SMTP_FROM")
    @classmethod
    def _validate_smtp_from(cls, value: str) -> str:
        if "\r" in value or "\n" in value:
            raise ValueError("SMTP_FROM must not contain newline characters.")
        _, addr = parseaddr(value)
        if not _is_valid_email_address(addr):
            raise ValueError("SMTP_FROM must contain a valid email address.")
        return value.strip()

    @field_validator("SMTP_REPLY_TO")
    @classmethod
    def _validate_smtp_reply_to(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if "\r" in value or "\n" in value:
            raise ValueError("SMTP_REPLY_TO must not contain newline characters.")
        _, addr = parseaddr(value)
        if not _is_valid_email_address(addr):
            raise ValueError("SMTP_REPLY_TO must contain a valid email address.")
        return value.strip()

    @model_validator(mode="after")
    def _validate_cross_field_rules(self) -> "AppConfig":
        # Collect every violation so one failed start-up names all variables to fix.
        # Messages name variables only, never their values.
        problems: list[str] = []
        has_smtp_user = self.SMTP_USERNAME is not None
        has_smtp_password = self.SMTP_PASSWORD is not None
        if has_smtp_user != has_smtp_password:
            problems.append("SMTP_USERNAME and SMTP_PASSWORD must both be set or both be omitted.")
        if has_smtp_user and self.SMTP_SECURITY == "none":
            problems.append("SMTP_SECURITY must be starttls or ssl when SMTP_USERNAME is set.")
        # Combinations that fail on every email: port 465 is implicit TLS (a plain or STARTTLS
        # client waits for a greeting that never comes); 587 and 25 greet in plain text.
        if self.SMTP_PORT == _SMTP_IMPLICIT_TLS_PORT and self.SMTP_SECURITY != "ssl":
            problems.append("SMTP_SECURITY must be ssl when SMTP_PORT is 465.")
        if self.SMTP_SECURITY == "ssl" and self.SMTP_PORT in _SMTP_PLAIN_GREETING_PORTS:
            problems.append("SMTP_SECURITY must be starttls, not ssl, when SMTP_PORT is 587 or 25.")
        if self.EMAIL_BACKOFF_MAX_SECONDS < self.EMAIL_BACKOFF_BASE_SECONDS:
            problems.append(
                "EMAIL_BACKOFF_MAX_SECONDS must be at least EMAIL_BACKOFF_BASE_SECONDS."
            )

        # Tests may use short throwaway secrets; every real environment needs a strong one.
        if (
            self.APP_ENV != "test"
            and len(self.JWT_SECRET.get_secret_value().strip()) < _MIN_JWT_SECRET_CHARS
        ):
            problems.append("JWT_SECRET must be at least 32 characters.")

        if self.APP_ENV == "production":
            problems.extend(self._production_problems())

        if problems:
            raise ValueError(" ".join(problems))
        return self

    def _production_problems(self) -> list[str]:
        # MIGRATION_DATABASE_URL is not required here: the API and worker never receive the owner
        # role's URL (#11). Alembic refuses to run without it in production (alembic/env.py).
        # DATABASE_URL must still name its role (no PGUSER/.pgpass fallback), and when the owner
        # URL is set as well, the two must name different roles.
        problems: list[str] = []
        db_raw = self.DATABASE_URL.get_secret_value()
        if self.MIGRATION_DATABASE_URL is None:
            if _extract_pg_role(db_raw) is None:
                problems.append(
                    "DATABASE_URL must specify an explicit database role in production."
                )
        elif _has_shared_or_missing_db_role(db_raw, self.MIGRATION_DATABASE_URL.get_secret_value()):
            problems.append(
                "DATABASE_URL and MIGRATION_DATABASE_URL must specify different explicit "
                "database roles in production."
            )
        client_id = self.GOOGLE_CLIENT_ID
        if (
            not client_id
            or any(ch.isspace() for ch in client_id)
            or client_id.startswith(".")
            or not client_id.endswith(_GOOGLE_CLIENT_ID_SUFFIX)
            or len(client_id) <= len(_GOOGLE_CLIENT_ID_SUFFIX)
        ):
            problems.append(
                "GOOGLE_CLIENT_ID must be non-empty and end with "
                ".apps.googleusercontent.com in production."
            )
        # The .env.example placeholder is long enough for local development, never for production.
        raw_jwt = self.JWT_SECRET.get_secret_value()
        if any(marker in raw_jwt.lower() for marker in _PLACEHOLDER_MARKERS):
            problems.append("JWT_SECRET must not use a placeholder value in production.")
        if not self.COOKIE_SECURE:
            problems.append("COOKIE_SECURE must be true in production.")
        for origin in self.CORS_ORIGINS:
            try:
                _validate_origin(origin, require_https=True)
            except ValueError as exc:
                problems.append(str(exc))
                break
        if self.SMTP_SECURITY == "none":
            problems.append("SMTP_SECURITY must not be 'none' in production.")
        return problems

    def safe_summary(self) -> dict[str, object]:
        """Return non-secret configuration fields suitable for a single startup log line.

        `SMTP_FROM` is intentionally kept unmasked because it is the public service sender
        address (not personal data or a credential), letting ops verify mail config on startup.
        """
        return {
            "APP_ENV": self.APP_ENV,
            "LOG_LEVEL": self.LOG_LEVEL,
            "DATABASE_URL_SET": True,
            "MIGRATION_DATABASE_URL_SET": self.MIGRATION_DATABASE_URL is not None,
            "GOOGLE_CLIENT_ID": self.GOOGLE_CLIENT_ID,
            "JWT_EXPIRE_MINUTES": self.JWT_EXPIRE_MINUTES,
            "COOKIE_SECURE": self.COOKIE_SECURE,
            "SUPER_ADMIN_EMAILS_COUNT": len(self.SUPER_ADMIN_EMAILS),
            "CORS_ORIGINS": list(self.CORS_ORIGINS),
            "ID_CARD_STORAGE_DIR": self.ID_CARD_STORAGE_DIR.as_posix(),
            "SMTP_HOST": self.SMTP_HOST,
            "SMTP_PORT": self.SMTP_PORT,
            "SMTP_AUTH_CONFIGURED": self.SMTP_USERNAME is not None,
            "SMTP_REPLY_TO_SET": self.SMTP_REPLY_TO is not None,
            "SMTP_FROM": self.SMTP_FROM,
            "SMTP_SECURITY": self.SMTP_SECURITY,
            "EMAIL_MAX_PER_MINUTE": self.EMAIL_MAX_PER_MINUTE,
            "EMAIL_DAILY_LIMIT": self.EMAIL_DAILY_LIMIT,
            "EMAIL_MAX_ATTEMPTS": self.EMAIL_MAX_ATTEMPTS,
            "EMAIL_POLL_INTERVAL_SECONDS": self.EMAIL_POLL_INTERVAL_SECONDS,
            "EMAIL_BATCH_SIZE": self.EMAIL_BATCH_SIZE,
            "EMAIL_BACKOFF_BASE_SECONDS": self.EMAIL_BACKOFF_BASE_SECONDS,
            "EMAIL_BACKOFF_MAX_SECONDS": self.EMAIL_BACKOFF_MAX_SECONDS,
            "EMAIL_QUOTA_PAUSE_SECONDS": self.EMAIL_QUOTA_PAUSE_SECONDS,
        }


@lru_cache
def get_config() -> AppConfig:
    """Return a cached AppConfig instance."""
    return AppConfig()
