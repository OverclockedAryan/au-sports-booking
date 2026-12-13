"""programs table: name uniqueness and defaults; names only, no length (database.md, #14, #148)."""

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Program
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db


async def test_a_programme_is_a_name_and_an_active_flag(db_session: AsyncSession) -> None:
    """ADR-012: programmes no longer carry a duration; expiry never depends on them."""
    connection = await db_session.connection()
    columns = await connection.run_sync(
        lambda sync_conn: [column["name"] for column in inspect(sync_conn).get_columns("programs")]
    )
    checks = await connection.run_sync(
        lambda sync_conn: inspect(sync_conn).get_check_constraints("programs")
    )

    assert columns == ["id", "name", "is_active"]
    assert checks == []


async def test_duplicate_name_is_rejected(db_session: AsyncSession) -> None:
    db_session.add(Program(name="BTech"))
    await db_session.commit()

    async with expect_violation(db_session, "uq_programs_name"):
        db_session.add(Program(name="BTech"))


async def test_is_active_defaults_to_true(db_session: AsyncSession) -> None:
    await db_session.execute(text("INSERT INTO programs (name) VALUES ('IMBA')"))

    program = (await db_session.execute(select(Program))).scalar_one()
    assert program.is_active is True
