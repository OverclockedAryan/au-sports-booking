"""Queries on ``programs``: reads only, no business rules, no commits."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.program import Program


async def list_active(session: AsyncSession) -> list[Program]:
    """Active programmes, ordered by name."""
    stmt = select(Program).where(Program.is_active.is_(True)).order_by(Program.name)
    return list((await session.scalars(stmt)).all())
