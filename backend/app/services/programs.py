"""Programmes: the onboarding list (``GET /programs``, #34) and its management (#67).

``list_active_programs`` is the smallest example of the backend layering in coding-standards.md:
the router validates and calls one service function, the service applies the rules and owns the
transaction, and the repository runs the query.

Programmes are names only (ADR-012). Super admins add, rename and turn them on or off; there is
no delete. Turning one off only hides it from ``GET /programs``: students already on it keep
their ``program_id``, their access and their bookings, and ``GET /me`` and ID checks still show
its name.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError, ErrorCode
from app.db.errors import map_integrity_error
from app.models.enums import AuditAction, AuditTarget
from app.models.program import Program
from app.models.user import User
from app.repositories import programs as programs_repo
from app.schemas.programs import AdminProgram, program_name_key
from app.services.audit import changed_fields, record_audit

__all__ = [
    "NOT_FOUND_MESSAGE",
    "create_program",
    "duplicate_name_message",
    "list_active_programs",
    "list_admin_programs",
    "update_program",
]

NOT_FOUND_MESSAGE: Final = "We couldn't find that programme."


def duplicate_name_message(existing_name: str) -> str:
    """The ``409 DUPLICATE_RESOURCE`` sentence, naming the programme that already has the name."""
    return f'There is already a programme called "{existing_name}". Pick a different name.'


async def list_active_programs(session: AsyncSession) -> list[Program]:
    """Programmes offered at onboarding and on ID checks: active ones only, by name.

    A read, so nothing to commit; ``get_session`` ends the transaction.
    """
    return await programs_repo.list_active(session)


def _item(program: Program, students_count: int) -> AdminProgram:
    return AdminProgram(
        id=program.id,
        name=program.name,
        is_active=program.is_active,
        students_count=students_count,
    )


@contextmanager
def _integrity_as_api_error() -> Iterator[None]:
    """Turn a ``uq_programs_name`` clash (a race the name lock did not cover) into a ``409``."""
    try:
        yield
    except IntegrityError as exc:
        if (mapped := map_integrity_error(exc)) is None:
            raise
        raise mapped from exc


async def _assert_name_free(
    session: AsyncSession, name: str, *, exclude_id: int | None = None
) -> None:
    """``409 DUPLICATE_RESOURCE`` if another programme already has the same name.

    "The same" compares ``program_name_key``: case, Unicode forms, invisible characters and
    repeated spaces are ignored. Every programme is read (a short list); ``exclude_id`` leaves out
    the programme being renamed, so it may change the case or spacing of its own name.
    """
    key = program_name_key(name)
    for program in await programs_repo.list_all(session):
        if program.id != exclude_id and program_name_key(program.name) == key:
            raise ApiError(409, ErrorCode.DUPLICATE_RESOURCE, duplicate_name_message(program.name))


async def list_admin_programs(session: AsyncSession) -> list[AdminProgram]:
    """Every programme, active or not, by name, each with how many students are on it."""
    programs = await programs_repo.list_all(session)
    counts = await programs_repo.student_counts(session)
    return [_item(program, counts.get(program.id, 0)) for program in programs]


async def create_program(
    session: AsyncSession, *, actor: User, name: str, is_active: bool
) -> AdminProgram:
    """Add a programme (``name`` already trimmed and checked by the schema) and audit it.

    ``409 DUPLICATE_RESOURCE`` when another programme has the same name (``program_name_key``).
    """
    await programs_repo.lock_program_names(session)
    await _assert_name_free(session, name)
    with _integrity_as_api_error():
        program = await programs_repo.add(session, name=name, is_active=is_active)
    await record_audit(
        session,
        actor=actor,
        action=AuditAction.PROGRAM_CREATED,
        target_type=AuditTarget.PROGRAM,
        target_id=program.id,
        after={"name": program.name, "is_active": program.is_active},
    )
    with _integrity_as_api_error():
        await session.commit()
    return _item(program, 0)


async def update_program(
    session: AsyncSession,
    *,
    actor: User,
    program_id: int,
    name: str | None,
    is_active: bool | None,
) -> AdminProgram:
    """Rename a programme and/or turn it on or off; ``None`` leaves that field as it is.

    ``404 NOT_FOUND`` for an unknown id, ``409 DUPLICATE_RESOURCE`` when another programme has
    the same name (``program_name_key``; changing only the case of its own name is fine). A
    body that changes nothing is a ``200`` no-op with no audit row. Never touches ``users``:
    students on a programme that is turned off keep it.
    """
    await programs_repo.lock_program_names(session)
    program = await programs_repo.get_for_no_key_update(session, program_id)
    if program is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, NOT_FOUND_MESSAGE)

    new_name = program.name if name is None else name
    new_active = program.is_active if is_active is None else is_active
    before, after = changed_fields(
        {"name": program.name, "is_active": program.is_active},
        {"name": new_name, "is_active": new_active},
    )
    if after:
        if new_name != program.name:
            await _assert_name_free(session, new_name, exclude_id=program.id)
        program.name = new_name
        program.is_active = new_active
        with _integrity_as_api_error():
            await session.flush()
        await record_audit(
            session,
            actor=actor,
            action=AuditAction.PROGRAM_UPDATED,
            target_type=AuditTarget.PROGRAM,
            target_id=program.id,
            before=before,
            after=after,
        )

    counts = await programs_repo.student_counts(session, [program.id])
    if after:
        with _integrity_as_api_error():
            await session.commit()
    return _item(program, counts.get(program.id, 0))
