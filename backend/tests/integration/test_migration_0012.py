"""Migration 0012 (#148, ADR-012) on a populated database: upgrade -> downgrade -> upgrade.

0012 drops ``programs.duration_years`` and ``system_settings.academic_year_end_month/day``, and
makes ``verification_validity_months`` ``NOT NULL DEFAULT 6`` with ``CHECK BETWEEN 1 AND 60``
(``NULL`` becomes 6; a value above 60, which the old ``> 0`` check allowed, becomes 60). Every
test leaves the shared test database at head, whatever happens.
"""

import asyncio
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import CommittedDb, make_alembic_config

pytestmark = [pytest.mark.db, pytest.mark.slow]

BEFORE = "0011"
REVISION = "0012"


def _config(engine: AsyncEngine) -> Config:
    return make_alembic_config(engine.url.render_as_string(hide_password=False))


async def _migrate(engine: AsyncEngine, action: str, target: str) -> None:
    await asyncio.to_thread(getattr(command, action), _config(engine), target)


async def _revision(engine: AsyncEngine) -> str | None:
    async with engine.connect() as conn:
        return await conn.run_sync(
            lambda sync: MigrationContext.configure(sync).get_current_revision()
        )


async def _execute(engine: AsyncEngine, sql: str, params: dict[str, Any] | None = None) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(sql), params or {})


async def _rows(engine: AsyncEngine, sql: str) -> list[dict[str, Any]]:
    async with engine.connect() as conn:
        return [dict(row) for row in (await conn.execute(text(sql))).mappings()]


def _describe(sync: Connection, table: str) -> dict[str, Any]:
    inspector = inspect(sync)
    return {
        "columns": {column["name"]: column for column in inspector.get_columns(table)},
        "checks": {
            str(check["name"]): check["sqltext"] for check in inspector.get_check_constraints(table)
        },
    }


async def _table(engine: AsyncEngine, table: str) -> dict[str, Any]:
    async with engine.connect() as conn:
        return await conn.run_sync(_describe, table)


async def _populate_at_0011(engine: AsyncEngine, months: int | None) -> None:
    """Rows as a pre-#148 install could hold them: lengths, a year end, a student on a programme."""
    await _execute(
        engine,
        "INSERT INTO programs (name, duration_years, is_active) VALUES "
        "('BTech', 4, true), ('IMBA', 5, true), ('Old', 3, false)",
    )
    await _execute(
        engine,
        "INSERT INTO system_settings (id, verification_validity_months, academic_year_end_month, "
        "academic_year_end_day, no_show_after_mins) VALUES (1, :months, 6, 30, 12)",
        {"months": months},
    )
    await _execute(
        engine,
        "INSERT INTO users (email, role, verification_status, program_id, admission_year) "
        "SELECT 'mig.student@ahduni.edu.in', 'student', 'PENDING', id, 2024 FROM programs "
        "WHERE name = 'IMBA'",
    )


@pytest.mark.parametrize(
    ("before", "after"),
    [(None, 6), (1, 1), (6, 6), (12, 12), (60, 60), (61, 60), (120, 60), (2_147_483_647, 60)],
)
async def test_upgrade_downgrade_upgrade_keeps_the_data(
    committed_db: CommittedDb, before: int | None, after: int
) -> None:
    engine = committed_db.engine
    try:
        await _migrate(engine, "downgrade", BEFORE)
        await _populate_at_0011(engine, before)

        await _migrate(engine, "upgrade", REVISION)
        upgraded_settings = await _rows(engine, "SELECT * FROM system_settings")
        upgraded_programs = await _rows(engine, "SELECT * FROM programs ORDER BY name")
        settings_table = await _table(engine, "system_settings")
        programs_table = await _table(engine, "programs")

        await _migrate(engine, "downgrade", BEFORE)
        downgraded_settings = await _rows(engine, "SELECT * FROM system_settings")
        downgraded_programs = await _rows(engine, "SELECT * FROM programs ORDER BY name")
        old_settings_table = await _table(engine, "system_settings")
        old_programs_table = await _table(engine, "programs")

        await _migrate(engine, "upgrade", REVISION)
        again = await _rows(engine, "SELECT * FROM system_settings")
        student = await _rows(
            engine,
            "SELECT p.name FROM users u JOIN programs p ON p.id = u.program_id "
            "WHERE u.email = 'mig.student@ahduni.edu.in'",
        )
    finally:
        await _migrate(engine, "upgrade", "head")

    # After 0012: the period is set, the old columns and checks are gone, nothing else changed.
    (row,) = upgraded_settings
    assert row["verification_validity_months"] == after
    assert row["no_show_after_mins"] == 12
    assert not any(name.startswith("academic_year") for name in row)
    assert [(p["name"], p["is_active"]) for p in upgraded_programs] == [
        ("BTech", True),
        ("IMBA", True),
        ("Old", False),
    ]
    assert all(set(p) == {"id", "name", "is_active"} for p in upgraded_programs)
    months_column = settings_table["columns"]["verification_validity_months"]
    assert months_column["nullable"] is False
    assert months_column["default"] == "6"
    assert "ck_system_settings_validity_months_range" in settings_table["checks"]
    assert not {
        "ck_system_settings_validity_positive",
        "ck_system_settings_year_end_pair",
        "ck_system_settings_year_end_range",
    } & set(settings_table["checks"])
    assert "duration_years" not in programs_table["columns"]
    assert programs_table["checks"] == {}

    # After the downgrade: the old schema is back, existing rows pass its checks.
    (old,) = downgraded_settings
    assert old["verification_validity_months"] == after
    assert (old["academic_year_end_month"], old["academic_year_end_day"]) == (None, None)
    assert old_settings_table["columns"]["verification_validity_months"]["nullable"] is True
    assert old_settings_table["columns"]["verification_validity_months"]["default"] is None
    assert {
        "ck_system_settings_validity_positive",
        "ck_system_settings_year_end_pair",
        "ck_system_settings_year_end_range",
    } <= set(old_settings_table["checks"])
    assert "ck_system_settings_validity_months_range" not in old_settings_table["checks"]
    assert all(1 <= p["duration_years"] <= 10 for p in downgraded_programs)
    assert old_programs_table["columns"]["duration_years"]["nullable"] is False
    # The temporary default used to fill existing rows is not left behind (0002 has none).
    assert old_programs_table["columns"]["duration_years"]["default"] is None
    assert "ck_programs_duration_years_range" in old_programs_table["checks"]

    # Upgrading again works and keeps the student on their programme.
    assert again[0]["verification_validity_months"] == after
    assert student == [{"name": "IMBA"}]


async def test_upgrade_on_an_empty_database_and_a_new_row_gets_six(
    committed_db: CommittedDb,
) -> None:
    engine = committed_db.engine
    try:
        await _migrate(engine, "downgrade", BEFORE)
        await _migrate(engine, "upgrade", REVISION)
        await _execute(engine, "INSERT INTO system_settings (id) VALUES (1)")
        await _execute(engine, "INSERT INTO programs (name) VALUES ('BSc')")
        rows = await _rows(engine, "SELECT verification_validity_months FROM system_settings")
    finally:
        await _migrate(engine, "upgrade", "head")

    assert rows == [{"verification_validity_months": 6}]
    # 0012 is the renewal migration; 0013 is the ID approver CHECK migration.
    assert await _revision(engine) == "0013"


async def test_downgrade_with_programmes_added_after_0012_fills_a_valid_length(
    committed_db: CommittedDb,
) -> None:
    """A programme created as a name only still satisfies the old 1..10 check on downgrade."""
    engine = committed_db.engine
    try:
        await _execute(engine, "INSERT INTO programs (name) VALUES ('BDes'), ('MA')")
        await _migrate(engine, "downgrade", BEFORE)
        rows = await _rows(engine, "SELECT name, duration_years FROM programs ORDER BY name")
        # The old schema needs a length again for new rows: nothing is invented for them.
        with pytest.raises(IntegrityError):
            await _execute(engine, "INSERT INTO programs (name) VALUES ('New')")
    finally:
        await _migrate(engine, "upgrade", "head")

    assert [row["name"] for row in rows] == ["BDes", "MA"]
    assert all(1 <= row["duration_years"] <= 10 for row in rows)


async def test_after_0012_null_and_out_of_range_periods_are_refused(
    committed_db: CommittedDb,
) -> None:
    engine = committed_db.engine
    await _execute(engine, "INSERT INTO system_settings (id) VALUES (1)")

    for value, sqlstate in ((None, "23502"), (0, "23514"), (61, "23514"), (-1, "23514")):
        with pytest.raises(IntegrityError) as excinfo:
            await _execute(
                engine, "UPDATE system_settings SET verification_validity_months = :v", {"v": value}
            )
        assert getattr(excinfo.value.orig, "sqlstate", None) == sqlstate

    assert await _rows(engine, "SELECT verification_validity_months FROM system_settings") == [
        {"verification_validity_months": 6}
    ]
