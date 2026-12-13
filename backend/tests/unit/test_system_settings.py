"""system_settings model, documented defaults, repository and get_settings without a database.

The database behaviour (server defaults, CHECKs, no caching with real sessions) is tested in
tests/integration/test_system_settings_table.py and tests/integration/test_get_settings.py.
"""

import re
from collections.abc import AsyncIterator, Iterator
from datetime import time
from typing import Annotated, Any, cast

import httpx
import pytest
from alembic.script import ScriptDirectory
from fastapi import Depends, FastAPI
from sqlalchemy import CheckConstraint, DefaultClause
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.schema import CreateTable

from app.api.deps import get_session, get_settings
from app.core.settings_defaults import SETTINGS_DEFAULTS, settings_defaults
from app.db.base import Base
from app.models import SystemSettings
from app.models.enums import QuotaScope, Role
from app.models.system_settings import SETTINGS_ID
from app.repositories.system_settings import (
    MISSING_ROW_MESSAGE,
    get_system_settings,
    get_system_settings_for_update,
)
from app.services.verification import MAX_VERIFIED_UNTIL_YEARS
from tests.conftest import make_alembic_config

TABLE = Base.metadata.tables["system_settings"]
_PG = postgresql.dialect()  # type: ignore[no-untyped-call]

# Row bookkeeping, not settings: not in SETTINGS_DEFAULTS.
BOOKKEEPING = {"id", "updated_by", "updated_at"}
# NULL = unlimited. verification_validity_months is 6 since ADR-012 (#148).
NO_DEFAULT = {"max_courts_per_day"}
CHECK_NAMES = {
    f"ck_system_settings_{suffix}"
    for suffix in (
        "singleton",
        "quota_scope",
        "id_approver_roles_valid",
        "hours_order",
        "positive_durations",
        "non_negative",
        "quota_positive",
        "validity_positive",
    )
}
# frontend/src/lib/api/types.ts: `export type QuotaScope = 'per_sport' | 'per_court';`
FRONTEND_QUOTA_SCOPE = {"per_sport", "per_court"}
# frontend/src/lib/api/types.ts, Settings:
# `id_approver_roles: Array<'super_admin' | 'reception_admin'>;`
FRONTEND_APPROVER_ROLES = {"super_admin", "reception_admin"}


def _ddl() -> str:
    return str(CreateTable(TABLE).compile(dialect=_PG))


def _check_sql(suffix: str) -> str:
    for constraint in TABLE.constraints:
        if isinstance(constraint, CheckConstraint) and str(constraint.name).endswith(suffix):
            return str(constraint.sqltext)
    raise AssertionError(f"no CHECK ending in {suffix!r}")


def _sql_literal(value: object) -> str:
    """How a documented default is written as a server default."""
    match value:
        case bool():
            return "true" if value else "false"
        case int():
            return str(value)
        case time():
            return f"'{value:%H:%M}'"
        case str():
            return f"'{value}'"
        case list():
            return "'{" + ",".join(value) + "}'"
    raise AssertionError(f"no SQL literal for {value!r}")


# --- Documented defaults ------------------------------------------------------------------


def test_defaults_cover_every_setting_column() -> None:
    assert set(SETTINGS_DEFAULTS) == {column.name for column in TABLE.columns} - BOOKKEEPING


@pytest.mark.parametrize(("name", "value"), SETTINGS_DEFAULTS.items())
def test_server_default_is_the_documented_default(name: str, value: object) -> None:
    column = TABLE.c[name]
    if value is None:
        assert column.server_default is None
        assert column.nullable
    else:
        assert isinstance(column.server_default, DefaultClause)
        assert str(column.server_default.arg) == _sql_literal(value)
        assert not column.nullable


def test_undecided_values_have_no_default() -> None:
    """Only max_courts_per_day (NULL = unlimited) has no default; never invent one."""
    assert {name for name, value in SETTINGS_DEFAULTS.items() if value is None} == NO_DEFAULT


def test_documented_values() -> None:
    assert SETTINGS_DEFAULTS["no_show_after_mins"] == 10
    assert SETTINGS_DEFAULTS["id_approver_roles"] == ["super_admin", "reception_admin"]
    assert SETTINGS_DEFAULTS["quota_scope"] == "per_sport"
    assert SETTINGS_DEFAULTS["opening_time"] == time(8, 0)
    assert SETTINGS_DEFAULTS["closing_time"] == time(20, 0)
    # Everyone renews every 6 months (ADR-012).
    assert SETTINGS_DEFAULTS["verification_validity_months"] == 6


def test_expiry_inputs_are_the_validity_period_only() -> None:
    """ADR-012 (#148): programmes are names only and the validity period is always set."""
    assert set(Base.metadata.tables["programs"].columns.keys()) == {"id", "name", "is_active"}
    assert not TABLE.c.verification_validity_months.nullable


def test_validity_months_are_bounded_by_the_ten_year_rule() -> None:
    """At most as long as a typed verified_until may be (10 years), so add_months never
    overflows a date for any stored value (#148 review)."""
    assert _check_sql("validity_positive") == (
        f"verification_validity_months BETWEEN 1 AND {12 * MAX_VERIFIED_UNTIL_YEARS}"
    )


def test_settings_defaults_mapping_is_read_only() -> None:
    mapping = cast(dict[str, object], SETTINGS_DEFAULTS)
    with pytest.raises(TypeError):
        mapping["no_show_after_mins"] = 0
    with pytest.raises(TypeError):
        del mapping["no_show_after_mins"]
    assert SETTINGS_DEFAULTS["no_show_after_mins"] == 10


def test_settings_defaults_returns_an_independent_copy() -> None:
    first = settings_defaults()
    second = settings_defaults()

    assert first == second == SETTINGS_DEFAULTS
    assert type(first) is dict
    assert first is not second
    assert first["id_approver_roles"] is not SETTINGS_DEFAULTS["id_approver_roles"]
    assert first["id_approver_roles"] is not second["id_approver_roles"]

    first["no_show_after_mins"] = 0
    roles = first["id_approver_roles"]
    assert isinstance(roles, list)
    roles.append("view_only")

    assert settings_defaults() == SETTINGS_DEFAULTS
    assert SETTINGS_DEFAULTS["no_show_after_mins"] == 10
    assert SETTINGS_DEFAULTS["id_approver_roles"] == ["super_admin", "reception_admin"]


def test_a_model_built_from_the_defaults_does_not_share_their_list() -> None:
    settings = SystemSettings(id=SETTINGS_ID, **settings_defaults())
    settings.id_approver_roles.remove("reception_admin")

    assert settings.id_approver_roles == ["super_admin"]
    assert SETTINGS_DEFAULTS["id_approver_roles"] == ["super_admin", "reception_admin"]


# --- Table definition ---------------------------------------------------------------------


def test_nullable_columns() -> None:
    nullable = {column.name for column in TABLE.columns if column.nullable}
    assert nullable == NO_DEFAULT | {"updated_by"}


def test_ddl() -> None:
    ddl = _ddl()
    assert "id INTEGER NOT NULL," in ddl  # a plain key, no SERIAL
    assert "opening_time TIME WITHOUT TIME ZONE DEFAULT '08:00' NOT NULL" in ddl
    assert "quota_scope VARCHAR(10) DEFAULT 'per_sport' NOT NULL" in ddl
    assert "id_approver_roles TEXT[] DEFAULT '{super_admin,reception_admin}' NOT NULL" in ddl
    assert "verification_validity_months INTEGER DEFAULT 6 NOT NULL" in ddl
    assert "updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in ddl
    assert (
        "CONSTRAINT fk_system_settings_updated_by_users FOREIGN KEY(updated_by) "
        "REFERENCES users (id)"
    ) in ddl
    assert set(re.findall(r"CONSTRAINT (ck_\w+) CHECK", ddl)) == CHECK_NAMES


def test_quota_scope_matches_the_frontend_and_the_check() -> None:
    assert {scope.value for scope in QuotaScope} == FRONTEND_QUOTA_SCOPE
    assert set(re.findall(r"'([^']*)'", _check_sql("quota_scope"))) == FRONTEND_QUOTA_SCOPE


def test_approver_roles_check_allows_only_the_frontend_roles() -> None:
    allowed = set(re.findall(r"'([^']*)'", _check_sql("id_approver_roles_valid")))
    assert allowed == FRONTEND_APPROVER_ROLES
    assert allowed == {Role.SUPER_ADMIN.value, Role.RECEPTION_ADMIN.value}


def test_approver_roles_check_matches_migration_0012() -> None:
    """Autogenerate (``alembic check``) never compares CHECK text, so pin the model's CHECK to the
    one migration 0012 creates."""
    script = ScriptDirectory.from_config(make_alembic_config("postgresql+asyncpg://unused/x_test"))
    revision = script.get_revision("0012")
    assert revision is not None
    assert _check_sql("id_approver_roles_valid") == revision.module.NEW_CHECK


def test_validity_check_matches_migration_0013() -> None:
    """The same pin for ``ck_system_settings_validity_positive`` and migration 0013."""
    script = ScriptDirectory.from_config(make_alembic_config("postgresql+asyncpg://unused/x_test"))
    revision = script.get_revision("0013")
    assert revision is not None
    assert _check_sql("validity_positive") == revision.module.VALIDITY_CHECK


# --- Model helpers ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (["super_admin", "reception_admin"], {Role.SUPER_ADMIN, Role.RECEPTION_ADMIN}),
        (["super_admin"], {Role.SUPER_ADMIN}),
    ],
)
def test_approver_roles(stored: list[str], expected: set[Role]) -> None:
    settings = SystemSettings(id_approver_roles=stored)
    assert settings.approver_roles == frozenset(expected)
    assert Role.VIEW_ONLY not in settings.approver_roles


# --- Repository and get_settings ----------------------------------------------------------


class _Result:
    def __init__(self, row: SystemSettings | None) -> None:
        self._row = row

    def scalar_one_or_none(self) -> SystemSettings | None:
        return self._row


class _FakeSession:
    """Stands in for ``AsyncSession``: records each statement and returns a fixed row."""

    def __init__(self, row: SystemSettings | None) -> None:
        self.row = row
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> _Result:
        self.statements.append(statement)
        return _Result(self.row)


def _as_session(fake: _FakeSession) -> AsyncSession:
    return cast(AsyncSession, fake)


async def test_get_system_settings_reads_the_singleton_row() -> None:
    row = SystemSettings(id=SETTINGS_ID)
    fake = _FakeSession(row)

    assert await get_system_settings(_as_session(fake)) is row

    (statement,) = fake.statements
    sql = str(statement.compile(dialect=_PG))
    assert "FROM system_settings" in sql
    assert "WHERE system_settings.id = " in sql
    assert "FOR UPDATE" not in sql
    # Refreshes an instance already in the session instead of returning stale values.
    assert statement.get_execution_options()["populate_existing"] is True


async def test_get_system_settings_for_update_locks_the_row() -> None:
    row = SystemSettings(id=SETTINGS_ID)
    fake = _FakeSession(row)

    assert await get_system_settings_for_update(_as_session(fake)) is row

    (statement,) = fake.statements
    sql = str(statement.compile(dialect=_PG))
    assert "WHERE system_settings.id = " in sql
    assert sql.endswith("FOR UPDATE")
    assert statement.get_execution_options()["populate_existing"] is True


async def test_get_system_settings_for_update_without_a_row_names_the_seed() -> None:
    with pytest.raises(RuntimeError, match=re.escape(MISSING_ROW_MESSAGE)):
        await get_system_settings_for_update(_as_session(_FakeSession(None)))


async def test_get_system_settings_without_a_row_names_the_seed() -> None:
    assert MISSING_ROW_MESSAGE == "system_settings row missing - run python -m app.seed"
    with pytest.raises(RuntimeError, match=re.escape(MISSING_ROW_MESSAGE)):
        await get_system_settings(_as_session(_FakeSession(None)))


async def test_get_settings_queries_the_database_for_every_request() -> None:
    rows: Iterator[SystemSettings] = iter(
        [
            SystemSettings(id=SETTINGS_ID, no_show_after_mins=10),
            SystemSettings(id=SETTINGS_ID, no_show_after_mins=25),
        ]
    )
    sessions: list[_FakeSession] = []

    async def fake_get_session() -> AsyncIterator[_FakeSession]:
        session = _FakeSession(next(rows))
        sessions.append(session)
        yield session

    app = FastAPI()

    @app.get("/probe")
    async def probe(
        settings: Annotated[SystemSettings, Depends(get_settings)],
    ) -> dict[str, int]:
        return {"no_show_after_mins": settings.no_show_after_mins}

    app.dependency_overrides[get_session] = fake_get_session
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        first = await client.get("/probe")
        second = await client.get("/probe")

    assert first.json() == {"no_show_after_mins": 10}
    assert second.json() == {"no_show_after_mins": 25}
    assert [len(session.statements) for session in sessions] == [1, 1]
