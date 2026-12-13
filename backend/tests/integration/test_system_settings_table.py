"""system_settings table: server defaults, singleton and rule CHECKs, FK, repository (#17, #148)."""

import asyncio
import re
from datetime import UTC, datetime, time
from enum import StrEnum
from typing import Any

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import insert, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import selectinload

from app.core.settings_defaults import SETTINGS_DEFAULTS, settings_defaults
from app.models import SystemSettings, User
from app.models.enums import QuotaScope, Role, VerificationStatus
from app.models.system_settings import SETTINGS_ID
from app.repositories.system_settings import (
    MISSING_ROW_MESSAGE,
    get_system_settings,
    get_system_settings_for_update,
)
from tests.conftest import make_alembic_config
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db

# Row bookkeeping, not settings: not in SETTINGS_DEFAULTS.
BOOKKEEPING = {"id", "updated_by", "updated_at"}
INSERT_DEFAULT_ROW = text("INSERT INTO system_settings (id) VALUES (1)")


async def _insert(session: AsyncSession, **values: Any) -> None:
    """Insert the singleton row with ``values``; every other column takes its server default."""
    await session.execute(insert(SystemSettings).values(id=SETTINGS_ID, **values))


def _settings_of(settings: SystemSettings) -> dict[str, object]:
    return {name: getattr(settings, name) for name in SETTINGS_DEFAULTS}


# --- Server defaults ----------------------------------------------------------------------


async def test_inserting_only_the_id_yields_the_documented_defaults(
    db_session: AsyncSession,
) -> None:
    await db_session.execute(INSERT_DEFAULT_ROW)

    row = (await db_session.execute(text("SELECT * FROM system_settings"))).mappings().one()

    assert {name: value for name, value in row.items() if name not in BOOKKEEPING} == (
        SETTINGS_DEFAULTS
    )
    assert row["id_approver_roles"] == ["super_admin", "reception_admin"]
    assert row["no_show_after_mins"] == 10
    # Everyone renews every 6 months (ADR-012).
    assert row["verification_validity_months"] == 6
    assert row["id"] == SETTINGS_ID
    assert row["updated_by"] is None
    assert row["updated_at"].tzinfo is not None


async def test_model_reads_the_default_row(db_session: AsyncSession) -> None:
    await db_session.execute(INSERT_DEFAULT_ROW)

    settings = await get_system_settings(db_session)

    assert _settings_of(settings) == SETTINGS_DEFAULTS
    assert settings.quota_scope is QuotaScope.PER_SPORT
    assert settings.opening_time == time(8, 0)
    assert settings.approver_roles == frozenset({Role.SUPER_ADMIN, Role.RECEPTION_ADMIN})
    assert settings.verification_validity_months == 6
    assert settings.updated_by is None


async def test_orm_insert_gets_the_server_defaults(db_session: AsyncSession) -> None:
    db_session.add(SystemSettings(id=SETTINGS_ID))
    await db_session.flush()

    assert _settings_of(await get_system_settings(db_session)) == SETTINGS_DEFAULTS


async def test_a_row_built_from_settings_defaults_equals_the_server_defaults(
    db_session: AsyncSession,
) -> None:
    """The seed / "reset to defaults" path: explicit values, same result as the server defaults."""
    settings = SystemSettings(id=SETTINGS_ID, **settings_defaults())
    assert settings.id_approver_roles is not SETTINGS_DEFAULTS["id_approver_roles"]
    db_session.add(settings)
    await db_session.flush()

    assert _settings_of(await get_system_settings(db_session)) == SETTINGS_DEFAULTS


# --- Singleton ----------------------------------------------------------------------------


async def test_a_row_with_id_2_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_system_settings_singleton"):
        await db_session.execute(text("INSERT INTO system_settings (id) VALUES (2)"))


async def test_a_second_row_with_id_1_is_rejected(db_session: AsyncSession) -> None:
    await db_session.execute(INSERT_DEFAULT_ROW)
    await db_session.commit()  # keep the row when the failing INSERT is rolled back

    async with expect_violation(db_session, "pk_system_settings"):
        await db_session.execute(INSERT_DEFAULT_ROW)


# --- Who approves IDs ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "roles",
    [
        ["reception_admin"],
        ["super_admin", "view_only"],
        ["super_admin", "student"],
        ["view_only"],
        [],
        ["super_admin", None],
        # Each role at most once (migration 0012).
        ["super_admin", "super_admin"],
        ["super_admin", "reception_admin", "reception_admin"],
        [["super_admin"], ["reception_admin"]],
    ],
)
async def test_invalid_id_approver_roles_are_rejected(
    db_session: AsyncSession, roles: list[str | None] | list[list[str]]
) -> None:
    async with expect_violation(db_session, "ck_system_settings_id_approver_roles_valid"):
        await db_session.execute(
            text("INSERT INTO system_settings (id, id_approver_roles) VALUES (1, :roles)"),
            {"roles": roles},
        )


@pytest.mark.parametrize(
    "roles",
    [["super_admin"], ["super_admin", "reception_admin"], ["reception_admin", "super_admin"]],
)
async def test_valid_id_approver_roles_are_accepted(
    db_session: AsyncSession, roles: list[str]
) -> None:
    await db_session.execute(
        text("INSERT INTO system_settings (id, id_approver_roles) VALUES (1, :roles)"),
        {"roles": roles},
    )

    settings = await get_system_settings(db_session)
    assert settings.id_approver_roles == roles
    assert settings.approver_roles == frozenset(Role(role) for role in roles)


# --- Rule CHECKs (backstops for 400 INVALID_SETTINGS) -------------------------------------


async def test_opening_after_closing_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_system_settings_hours_order"):
        await db_session.execute(
            text(
                "INSERT INTO system_settings (id, opening_time, closing_time) "
                "VALUES (1, '20:00', '08:00')"
            )
        )


async def test_opening_equal_to_closing_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_system_settings_hours_order"):
        await _insert(db_session, opening_time=time(8, 0), closing_time=time(8, 0))


async def test_any_hh_mm_hours_are_accepted(db_session: AsyncSession) -> None:
    await _insert(db_session, opening_time=time(8, 10), closing_time=time(20, 0))

    settings = await get_system_settings(db_session)
    assert (settings.opening_time, settings.closing_time) == (time(8, 10), time(20, 0))


@pytest.mark.parametrize(
    "column", ["slot_duration_mins", "block_granularity_mins", "max_block_series_days"]
)
async def test_zero_durations_are_rejected(db_session: AsyncSession, column: str) -> None:
    async with expect_violation(db_session, "ck_system_settings_positive_durations"):
        await _insert(db_session, **{column: 0})


NON_NEGATIVE = [
    "walk_in_cutoff_mins",
    "self_cancel_cutoff_mins",
    "advance_booking_days",
    "no_show_after_mins",
    "expiry_reminder_days",
]


async def test_negative_no_show_after_mins_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_system_settings_non_negative"):
        await db_session.execute(
            text("INSERT INTO system_settings (id, no_show_after_mins) VALUES (1, -1)")
        )


@pytest.mark.parametrize("column", NON_NEGATIVE)
async def test_negative_minutes_and_days_are_rejected(
    db_session: AsyncSession, column: str
) -> None:
    async with expect_violation(db_session, "ck_system_settings_non_negative"):
        await _insert(db_session, **{column: -1})


async def test_zero_minutes_and_days_are_accepted(db_session: AsyncSession) -> None:
    """0 has a meaning: e.g. self-cancel any time before the start, same-day booking only."""
    await _insert(db_session, **dict.fromkeys(NON_NEGATIVE, 0))

    settings = await get_system_settings(db_session)
    assert {column: getattr(settings, column) for column in NON_NEGATIVE} == dict.fromkeys(
        NON_NEGATIVE, 0
    )


@pytest.mark.parametrize("values", [{"default_daily_quota": 0}, {"max_courts_per_day": 0}], ids=str)
async def test_quotas_below_one_are_rejected(
    db_session: AsyncSession, values: dict[str, int]
) -> None:
    async with expect_violation(db_session, "ck_system_settings_quota_positive"):
        await _insert(db_session, **values)


async def test_max_courts_per_day_of_one_is_accepted(db_session: AsyncSession) -> None:
    await _insert(db_session, max_courts_per_day=1)

    assert (await get_system_settings(db_session)).max_courts_per_day == 1


@pytest.mark.parametrize("months", [0, -1, 121, 100_000])
async def test_validity_months_outside_1_to_120_are_rejected(
    db_session: AsyncSession, months: int
) -> None:
    async with expect_violation(db_session, "ck_system_settings_validity_positive"):
        await _insert(db_session, verification_validity_months=months)


@pytest.mark.parametrize("months", [1, 120])
async def test_validity_months_at_the_bounds_are_accepted(
    db_session: AsyncSession, months: int
) -> None:
    await _insert(db_session, verification_validity_months=months)

    assert (await get_system_settings(db_session)).verification_validity_months == months


async def test_a_different_validity_is_accepted(db_session: AsyncSession) -> None:
    await _insert(db_session, verification_validity_months=12)

    assert (await get_system_settings(db_session)).verification_validity_months == 12


async def test_a_null_validity_is_rejected(db_session: AsyncSession) -> None:
    """ADR-012: approvals always get a computed date, so the period can never be "not set"."""
    with pytest.raises(IntegrityError, match="verification_validity_months"):
        await db_session.execute(
            text("INSERT INTO system_settings (id, verification_validity_months) VALUES (1, NULL)")
        )
    await db_session.rollback()


async def test_unknown_quota_scope_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_system_settings_quota_scope"):
        await db_session.execute(
            text("INSERT INTO system_settings (id, quota_scope) VALUES (1, 'per_day')")
        )


async def test_per_court_quota_scope_is_accepted(db_session: AsyncSession) -> None:
    await _insert(db_session, quota_scope=QuotaScope.PER_COURT)

    assert (await get_system_settings(db_session)).quota_scope is QuotaScope.PER_COURT


async def _check_values(session: AsyncSession, constraint: str) -> set[str]:
    definition = (
        await session.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = :name AND conrelid = 'system_settings'::regclass"
            ),
            {"name": constraint},
        )
    ).scalar_one()
    return set(re.findall(r"'([^']*)'", definition))


@pytest.mark.parametrize(
    ("constraint", "expected"),
    [
        ("ck_system_settings_quota_scope", list(QuotaScope)),
        ("ck_system_settings_id_approver_roles_valid", [Role.SUPER_ADMIN, Role.RECEPTION_ADMIN]),
    ],
)
async def test_check_constraint_values_match_the_enums(
    db_session: AsyncSession, constraint: str, expected: list[StrEnum]
) -> None:
    assert await _check_values(db_session, constraint) == {member.value for member in expected}


# --- updated_by / updated_at --------------------------------------------------------------


async def test_updated_by_must_be_a_user(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "fk_system_settings_updated_by_users"):
        await db_session.execute(
            text(
                "INSERT INTO system_settings (id, updated_by) "
                "VALUES (1, '00000000-0000-4000-8000-000000000000')"
            )
        )


async def test_updater_relationship(db_session: AsyncSession) -> None:
    admin = User(
        email="sonia.mehta@ahduni.edu.in",
        full_name="Sonia Mehta",
        role=Role.SUPER_ADMIN,
        verification_status=VerificationStatus.APPROVED,
    )
    db_session.add(admin)
    await db_session.flush()
    await _insert(db_session, updated_by=admin.id)
    await db_session.commit()
    db_session.expunge_all()

    settings = (
        await db_session.execute(
            select(SystemSettings).options(selectinload(SystemSettings.updater))
        )
    ).scalar_one()

    assert settings.updater is not None
    assert settings.updater.email == "sonia.mehta@ahduni.edu.in"


async def test_orm_update_refreshes_updated_at(db_session: AsyncSession) -> None:
    saved_at = datetime(2026, 1, 1, tzinfo=UTC)
    await _insert(db_session, updated_at=saved_at)
    settings = await get_system_settings(db_session)
    assert settings.updated_at == saved_at

    settings.no_show_after_mins = 15
    await db_session.flush()

    settings = await get_system_settings(db_session)
    assert settings.no_show_after_mins == 15
    assert settings.updated_at > saved_at


# --- Repository ---------------------------------------------------------------------------


async def test_missing_row_names_the_seed(db_session: AsyncSession) -> None:
    with pytest.raises(RuntimeError, match=re.escape(MISSING_ROW_MESSAGE)):
        await get_system_settings(db_session)


async def test_reading_again_in_the_same_session_returns_current_values(
    db_session: AsyncSession,
) -> None:
    await db_session.execute(INSERT_DEFAULT_ROW)
    settings = await get_system_settings(db_session)
    assert settings.no_show_after_mins == 10

    # A change the identity map does not know about, e.g. from another process.
    await db_session.execute(text("UPDATE system_settings SET no_show_after_mins = 20"))

    locked = await get_system_settings_for_update(db_session)
    assert locked is settings
    assert locked.no_show_after_mins == 20


# --- Migration ----------------------------------------------------------------------------


async def test_downgrading_0007_drops_system_settings(migrated_engine: AsyncEngine) -> None:
    cfg = make_alembic_config(migrated_engine.url.render_as_string(hide_password=False))
    revision = ScriptDirectory.from_config(cfg).get_revision("0007")
    assert revision is not None
    assert isinstance(revision.down_revision, str)

    try:
        await asyncio.to_thread(command.downgrade, cfg, revision.down_revision)
        async with migrated_engine.connect() as conn:
            tables = await conn.run_sync(
                lambda sync_conn: set(inspect(sync_conn).get_table_names())
            )
        assert "system_settings" not in tables
        assert "users" in tables
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")


async def _committed(engine: AsyncEngine, sql: str, **params: object) -> list[dict[str, Any]]:
    """Run ``sql`` in its own committed transaction (Alembic runs on other connections)."""
    async with engine.begin() as conn:
        result = await conn.execute(text(sql), params)
        return [dict(row) for row in result.mappings().all()] if result.returns_rows else []


async def _columns(engine: AsyncEngine, table: str) -> set[str]:
    async with engine.connect() as conn:
        return await conn.run_sync(
            lambda sync_conn: {column["name"] for column in inspect(sync_conn).get_columns(table)}
        )


@pytest.mark.parametrize(("stored", "expected"), [(None, 6), (12, 12), (120, 120), (500, 120)])
async def test_0013_sets_a_missing_validity_to_six_and_keeps_a_chosen_one(
    migrated_engine: AsyncEngine, stored: int | None, expected: int
) -> None:
    """Upgrading a database from before ADR-012: "not set yet" becomes 6, a chosen value in
    1..120 stays and a larger one becomes 120 (the new CHECK), programmes keep their names, and
    the programme-length and academic-year columns that the downgrade brings back are dropped.
    """
    cfg = make_alembic_config(migrated_engine.url.render_as_string(hide_password=False))
    revision = ScriptDirectory.from_config(cfg).get_revision("0013")
    assert revision is not None
    assert isinstance(revision.down_revision, str)
    program = "Migration BTech 0013"

    try:
        await asyncio.to_thread(command.downgrade, cfg, revision.down_revision)
        assert await _columns(migrated_engine, "programs") > {"id", "name", "is_active"}
        assert await _columns(migrated_engine, "system_settings") > set(SETTINGS_DEFAULTS)
        await _committed(
            migrated_engine,
            "INSERT INTO system_settings (id, verification_validity_months) VALUES (1, :months)",
            months=stored,
        )
        await _committed(
            migrated_engine, "INSERT INTO programs (name) VALUES (:name)", name=program
        )

        await asyncio.to_thread(command.upgrade, cfg, "0013")

        rows = await _committed(migrated_engine, "SELECT * FROM system_settings")
        assert [row["verification_validity_months"] for row in rows] == [expected]
        assert set(rows[0]) == set(SETTINGS_DEFAULTS) | BOOKKEEPING
        assert await _columns(migrated_engine, "programs") == {"id", "name", "is_active"}
        names = await _committed(
            migrated_engine, "SELECT name FROM programs WHERE name = :name", name=program
        )
        assert names == [{"name": program}]
    finally:
        await _committed(migrated_engine, "DELETE FROM system_settings")
        await _committed(migrated_engine, "DELETE FROM programs WHERE name = :name", name=program)
        await asyncio.to_thread(command.upgrade, cfg, "head")
