"""docker-compose.yml gives api and worker every AppConfig variable but the owner URL (#11)."""

import re
from pathlib import Path

from app.core.config import AppConfig

COMPOSE_FILE = Path(__file__).resolve().parents[3] / "docker-compose.yml"
OWNER_ONLY = {"MIGRATION_DATABASE_URL"}
NEVER_IN_APP_ENV = {
    "MIGRATION_DATABASE_URL",
    "POSTGRES_PASSWORD",
    "DB_OWNER_USER",
    "DB_OWNER_PASSWORD",
    "DB_APP_PASSWORD",
}


def _app_environment(text: str) -> list[str]:
    """Return the variable names listed under the `x-app-environment` anchor."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("x-app-environment:"))
    names: list[str] = []
    for line in lines[start + 1 :]:
        if not line.startswith(" "):
            break
        match = re.fullmatch(r"\s+-\s+([A-Z][A-Z0-9_]*)\s*", line)
        if match:
            names.append(match.group(1))
    return names


def test_api_and_worker_get_app_config_but_no_owner_or_superuser_secret() -> None:
    text = COMPOSE_FILE.read_text(encoding="utf-8")
    names = _app_environment(text)

    assert len(names) == len(set(names))
    assert set(names) == set(AppConfig.model_fields) - OWNER_ONLY
    assert not set(names) & NEVER_IN_APP_ENV
    # Both long-running services use the list above, and no service loads .env wholesale.
    assert text.count("environment: *app-environment") == 2
    assert "env_file" not in text
