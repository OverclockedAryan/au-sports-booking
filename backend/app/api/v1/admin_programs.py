"""Programmes endpoints under ``/admin/programs`` (api-design.md "Booking Rules, Courts & Spots,
Programmes"; #67). Super admins only (``MANAGE_SETUP``); names only, no delete (ADR-012).
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audit import audit_actions
from app.api.deps import get_session
from app.auth.dependencies import NO_STORE, get_current_user
from app.auth.permissions import Permission, require_permission
from app.models.enums import AuditAction
from app.models.user import User
from app.schemas.booking import INT4_MAX, INT4_MIN
from app.schemas.programs import AdminProgram, CreateProgramRequest, UpdateProgramRequest
from app.services import programs as programs_service

router = APIRouter(
    prefix="/admin/programs",
    tags=["admin-programs"],
    dependencies=[Depends(require_permission(Permission.MANAGE_SETUP))],
)

# ``programs.id`` is a PostgreSQL INTEGER: an id it cannot hold is a 422, not a driver overflow
# (500); any other unknown id is 404 NOT_FOUND.
ProgramId = Annotated[int, Path(ge=INT4_MIN, le=INT4_MAX)]

_DUPLICATE: dict[int | str, dict[str, Any]] = {
    409: {"description": "`DUPLICATE_RESOURCE`: another programme has this name (any case)."}
}
_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"description": "`NOT_FOUND`: no programme has this id."}
}


@router.get(
    "",
    response_model=list[AdminProgram],
    summary="All programmes, including inactive ones, sorted by name",
)
async def list_programs(
    session: Annotated[AsyncSession, Depends(get_session)],
    response: Response,
) -> list[AdminProgram]:
    """Super admins only. Each item carries ``students_count`` (students on that programme)."""
    response.headers["Cache-Control"] = NO_STORE
    return await programs_service.list_admin_programs(session)


@router.post(
    "",
    response_model=AdminProgram,
    status_code=status.HTTP_201_CREATED,
    responses=_DUPLICATE,
    summary="Add a programme",
    openapi_extra=audit_actions(AuditAction.PROGRAM_CREATED),
)
async def create_program(
    body: CreateProgramRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    actor: Annotated[User, Depends(get_current_user)],
    response: Response,
) -> AdminProgram:
    """Name trimmed, 1-80 characters, unique ignoring case; ``is_active`` defaults to ``true``."""
    response.headers["Cache-Control"] = NO_STORE
    return await programs_service.create_program(
        session, actor=actor, name=body.name, is_active=body.is_active
    )


@router.patch(
    "/{program_id}",
    response_model=AdminProgram,
    responses=_DUPLICATE | _NOT_FOUND,
    summary="Rename a programme or turn it on or off",
    openapi_extra=audit_actions(AuditAction.PROGRAM_UPDATED),
)
async def update_program(
    program_id: ProgramId,
    body: UpdateProgramRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    actor: Annotated[User, Depends(get_current_user)],
    response: Response,
) -> AdminProgram:
    """Partial update. Turning a programme off hides it from ``GET /programs`` only."""
    response.headers["Cache-Control"] = NO_STORE
    return await programs_service.update_program(
        session,
        actor=actor,
        program_id=program_id,
        name=body.name,
        is_active=body.is_active,
    )
