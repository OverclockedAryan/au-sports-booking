"""programs table: name uniqueness, duration range and defaults (database.md, #14)."""

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Program
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db


@pytest.mark.parametrize("years", [1, 4, 10])
async def test_duration_years_in_range_is_accepted(db_session: AsyncSession, years: int) -> None:
    db_session.add(Program(name="BTech", duration_years=years))
    await db_session.flush()


@pytest.mark.parametrize("years", [0, 11])
async def test_duration_years_out_of_range_is_rejected(
    db_session: AsyncSession, years: int
) -> None:
    async with expect_violation(db_session, "ck_programs_duration_years_range"):
        db_session.add(Program(name="BTech", duration_years=years))


async def test_duplicate_name_is_rejected(db_session: AsyncSession) -> None:
    db_session.add(Program(name="BTech", duration_years=4))
    await db_session.commit()

    async with expect_violation(db_session, "uq_programs_name"):
        db_session.add(Program(name="BTech", duration_years=5))


async def test_is_active_defaults_to_true(db_session: AsyncSession) -> None:
    await db_session.execute(text("INSERT INTO programs (name, duration_years) VALUES ('IMBA', 5)"))

    program = (await db_session.execute(select(Program))).scalar_one()
    assert program.is_active is True
