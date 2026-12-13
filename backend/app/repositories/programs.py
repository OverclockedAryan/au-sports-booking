"""Queries on ``programs``: no business rules, no commits (writes flush only)."""

from collections.abc import Collection
from typing import Final

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import Role
from app.models.program import Program
from app.models.user import User

PROGRAM_NAMES_LOCK_KEY: Final = 0x50524F47
"""``pg_advisory_xact_lock`` key that serialises programme writes ("PROG" in ASCII hex).

``uq_programs_name`` compares names exactly; the "same name in any case" check is a read, so two
writes must not run it at the same time. The seed uses a different key (``0x5EED``).
"""
_LOCK_PROGRAM_NAMES = text("SELECT pg_advisory_xact_lock(:key)")


async def list_active(session: AsyncSession) -> list[Program]:
    """Active programmes, ordered by name."""
    stmt = select(Program).where(Program.is_active.is_(True)).order_by(Program.name)
    return list((await session.scalars(stmt)).all())


async def list_all(session: AsyncSession) -> list[Program]:
    """Every programme, active or not, ordered by name (then id)."""
    stmt = select(Program).order_by(Program.name, Program.id)
    return list((await session.scalars(stmt)).all())


async def get(session: AsyncSession, program_id: int) -> Program | None:
    """One programme by id (active or not), or ``None``."""
    return await session.get(Program, program_id)


async def lock_program_names(session: AsyncSession) -> None:
    """Wait for, then hold until the transaction ends, the programme-writes advisory lock.

    Take it first in every transaction that creates or changes a programme (before any row lock),
    so the duplicate-name check and the write happen as one step.
    """
    await session.execute(_LOCK_PROGRAM_NAMES, {"key": PROGRAM_NAMES_LOCK_KEY})


async def get_for_no_key_update(session: AsyncSession, program_id: int) -> Program | None:
    """Lock and re-read a programme ``FOR NO KEY UPDATE`` until the transaction ends, or ``None``.

    ``NO KEY``: the foreign-key checks of onboarding and ID-check corrections (``FOR KEY SHARE``
    on the programme) are not blocked while a Super admin renames or switches it off.
    """
    stmt = (
        select(Program)
        .where(Program.id == program_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def find_by_name_ignoring_case(
    session: AsyncSession, name: str, *, exclude_id: int | None = None
) -> Program | None:
    """A programme whose name equals ``name`` ignoring case (PostgreSQL ``lower()``), or ``None``.

    ``exclude_id`` leaves out the programme being renamed, so changing only the case of its own
    name is not a clash.
    """
    stmt = select(Program).where(func.lower(Program.name) == func.lower(name))
    if exclude_id is not None:
        stmt = stmt.where(Program.id != exclude_id)
    return (await session.scalars(stmt.order_by(Program.id).limit(1))).first()


async def add(session: AsyncSession, *, name: str, is_active: bool) -> Program:
    """Insert a programme and flush it (``uq_programs_name`` may raise ``IntegrityError``)."""
    program = Program(name=name, is_active=is_active)
    session.add(program)
    await session.flush()
    return program


async def student_counts(
    session: AsyncSession, program_ids: Collection[int] | None = None
) -> dict[int, int]:
    """How many students have each programme on their account: ``{program_id: count}``.

    Every verification status counts; staff rows never do. Programmes nobody uses are absent
    (read them as ``0``). ``program_ids`` limits the count to those programmes.
    """
    stmt = (
        select(User.program_id, func.count())
        .where(User.role == Role.STUDENT, User.program_id.is_not(None))
        .group_by(User.program_id)
    )
    if program_ids is not None:
        if not program_ids:
            return {}
        stmt = stmt.where(User.program_id.in_(program_ids))
    rows = (await session.execute(stmt)).all()
    return {program_id: count for program_id, count in rows if program_id is not None}
