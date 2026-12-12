"""Programmes students can choose (api-design.md ``GET /programs``, served by #34).

The smallest example of the backend layering in coding-standards.md: the router validates and
calls one service function, the service applies the rules and owns the transaction, and the
repository runs the query.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.program import Program
from app.repositories import programs as programs_repo


async def list_active_programs(session: AsyncSession) -> list[Program]:
    """Programmes offered at onboarding and on ID checks: active ones only, by name.

    A read, so nothing to commit; ``get_session`` ends the transaction.
    """
    return await programs_repo.list_active(session)
