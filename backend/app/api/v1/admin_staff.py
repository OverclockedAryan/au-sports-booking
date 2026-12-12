"""Staff & roles endpoints under ``/admin/staff`` (api-design.md "Staff & Roles"; #68)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audit import audit_actions
from app.api.deps import get_app_config, get_session
from app.auth.dependencies import NO_STORE, get_current_user
from app.auth.permissions import Permission, require_permission
from app.core.config import AppConfig
from app.models.enums import AuditAction, Role
from app.models.user import User
from app.schemas.staff import AddStaffRequest, StaffList, StaffMember, UpdateStaffRequest
from app.services import staff as staff_service

router = APIRouter(
    prefix="/admin/staff",
    tags=["admin-staff"],
    dependencies=[Depends(require_permission(Permission.MANAGE_STAFF))],
)


@router.get(
    "",
    response_model=StaffList,
    summary="List all staff members",
)
async def list_staff(
    session: Annotated[AsyncSession, Depends(get_session)],
    actor: Annotated[User, Depends(get_current_user)],
    response: Response,
) -> StaffList:
    """Super admins only. Ordered ``super_admin -> reception_admin -> view_only``, then name."""
    response.headers["Cache-Control"] = NO_STORE
    return await staff_service.list_staff(session, actor=actor)


@router.post(
    "",
    response_model=StaffMember,
    status_code=status.HTTP_201_CREATED,
    summary="Add a staff member by AU email",
    openapi_extra=audit_actions(AuditAction.STAFF_ADDED),
)
async def add_staff(
    body: AddStaffRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    actor: Annotated[User, Depends(get_current_user)],
    response: Response,
) -> StaffMember:
    """Pre-create a staff row or switch an existing student to a staff role. Super admins only."""
    response.headers["Cache-Control"] = NO_STORE
    return await staff_service.add_staff(
        session,
        actor=actor,
        email=body.email,
        role=Role(body.role),
    )


@router.patch(
    "/{user_id}",
    response_model=StaffMember,
    summary="Change a staff member's role",
    openapi_extra=audit_actions(AuditAction.STAFF_ROLE_CHANGED),
)
async def change_staff_role(
    user_id: uuid.UUID,
    body: UpdateStaffRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    actor: Annotated[User, Depends(get_current_user)],
    response: Response,
) -> StaffMember:
    """Change a staff role; refuses demoting the last signed-in Super admin (``409``)."""
    response.headers["Cache-Control"] = NO_STORE
    return await staff_service.change_staff_role(
        session,
        actor=actor,
        user_id=user_id,
        role=Role(body.role),
    )


@router.delete(
    "/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a staff member",
    openapi_extra=audit_actions(AuditAction.STAFF_REMOVED),
)
async def remove_staff(
    user_id: uuid.UUID,
    config: Annotated[AppConfig, Depends(get_app_config)],
    session: Annotated[AsyncSession, Depends(get_session)],
    actor: Annotated[User, Depends(get_current_user)],
    response: Response,
) -> None:
    """Delete an unused pre-created row or revert a used account to ``student`` / ``PENDING``."""
    response.headers["Cache-Control"] = NO_STORE
    await staff_service.remove_staff(
        session, actor=actor, user_id=user_id, super_admin_emails=config.SUPER_ADMIN_EMAILS
    )
