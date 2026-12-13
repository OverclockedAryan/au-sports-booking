"""programs table: name uniqueness and defaults (database.md, #14); names only since ADR-012."""

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Program
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db


async def test_duplicate_name_is_rejected(db_session: AsyncSession) -> None:
    db_session.add(Program(name="BTech"))
    await db_session.commit()

    async with expect_violation(db_session, "uq_programs_name"):
        db_session.add(Program(name="BTech"))


async def test_is_active_defaults_to_true(db_session: AsyncSession) -> None:
    await db_session.execute(text("INSERT INTO programs (name) VALUES ('IMBA')"))

    program = (await db_session.execute(select(Program))).scalar_one()
    assert program.is_active is True


async def test_a_programme_is_a_name_and_an_active_flag_only(db_session: AsyncSession) -> None:
    """ADR-012 / #148: no programme length; expiry never depends on the programme."""

    def describe(sync_session: object) -> tuple[set[str], set[str]]:
        inspector = inspect(sync_session.connection())  # type: ignore[attr-defined]
        columns = {column["name"] for column in inspector.get_columns("programs")}
        checks = {str(check["name"]) for check in inspector.get_check_constraints("programs")}
        return columns, checks

    columns, checks = await db_session.run_sync(describe)

    assert columns == {"id", "name", "is_active"}
    assert checks == set()
