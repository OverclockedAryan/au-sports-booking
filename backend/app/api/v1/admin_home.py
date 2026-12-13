"""Staff Home under ``/admin`` (api-design.md "Home & Numbers"; #62).

``VIEW_DASHBOARD``: every staff role. The cards a role cannot act on come back as ``null``; the
service decides that from the caller's permissions, read from the database on every request.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_now, get_session, get_settings
from app.api.v1.me import UNAUTHENTICATED_RESPONSE
from app.auth.dependencies import NO_STORE, get_current_user
from app.auth.permissions import Permission, permissions_for, require_permission
from app.models.system_settings import SystemSettings
from app.models.user import User
from app.schemas.staff_home import StaffHomeOut
from app.services.staff_home import get_staff_home

router = APIRouter(
    prefix="/admin",
    tags=["admin-home"],
    dependencies=[Depends(require_permission(Permission.VIEW_DASHBOARD))],
)


@router.get(
    "/home",
    response_model=StaffHomeOut,
    responses=UNAUTHENTICATED_RESPONSE
    | {403: {"description": "`FORBIDDEN`: the caller is a student, not staff."}},
    summary='Staff Home: "Needs you now" cards and today\'s numbers, trimmed per role',
)
async def read_staff_home(
    user: Annotated[User, Depends(get_current_user)],
    settings: Annotated[SystemSettings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
    now: Annotated[datetime, Depends(get_now)],
    response: Response,
) -> StaffHomeOut:
    """All staff. ``ids_waiting`` is ``null`` without ``review_ids`` (roles outside
    ``id_approver_roles``) and ``upcoming_blocks`` without ``block_courts`` (View only)."""
    response.headers["Cache-Control"] = NO_STORE
    return await get_staff_home(
        session, settings=settings, permissions=permissions_for(user, settings), now=now
    )
