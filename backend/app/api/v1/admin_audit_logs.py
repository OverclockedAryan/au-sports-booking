"""Activity log endpoint ``GET /admin/audit-logs`` (api-design.md "History & Activity Log"; #71).

Super admins only (``VIEW_AUDIT_LOG``). Read-only on purpose: audit rows are written only by
``record_audit()`` inside the service that makes a change, and the table is append-only.
"""

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.auth.dependencies import NO_STORE
from app.auth.permissions import Permission, require_permission
from app.models.enums import AuditAction, AuditTarget
from app.schemas.audit_logs import AuditLogList
from app.services import activity_log

router = APIRouter(
    prefix="/admin/audit-logs",
    tags=["admin-audit-logs"],
    dependencies=[Depends(require_permission(Permission.VIEW_AUDIT_LOG))],
)

MAX_PAGE_SIZE = 100


@router.get(
    "",
    response_model=AuditLogList,
    summary="Activity log: every staff change, newest first, with a plain-English summary",
)
async def list_audit_logs(
    session: Annotated[AsyncSession, Depends(get_session)],
    response: Response,
    actor_id: Annotated[uuid.UUID | None, Query()] = None,
    action_type: Annotated[AuditAction | None, Query()] = None,
    target_type: Annotated[AuditTarget | None, Query()] = None,
    target_id: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    from_date: Annotated[date | None, Query()] = None,
    to_date: Annotated[date | None, Query()] = None,
    q: Annotated[
        str | None,
        Query(
            description="Case-insensitive literal search; trimmed length must be 2-100 characters."
        ),
    ] = None,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 25,
) -> AuditLogList:
    """Filter by actor, action, target, IST date range (inclusive) and ``q``. Super admins only."""
    response.headers["Cache-Control"] = NO_STORE
    return await activity_log.list_activity(
        session,
        actor_id=actor_id,
        action_type=action_type,
        target_type=target_type,
        target_id=target_id,
        from_date=from_date,
        to_date=to_date,
        q=q,
        page=page,
        page_size=page_size,
    )
