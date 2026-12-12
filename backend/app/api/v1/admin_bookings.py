"""Staff booking views under ``/admin/bookings`` (api-design.md "Today & Bookings").

``GET /admin/bookings/roster`` (#55). The Today board (#63), the overrides (#56, #57) and the
manual booking add their routes here; each route declares its own permission, because the views
need ``VIEW_BOOKINGS`` and the actions ``MANAGE_BOOKINGS``.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_now, get_session, get_settings
from app.api.v1.me import UNAUTHENTICATED_RESPONSE
from app.auth.dependencies import NO_STORE
from app.auth.permissions import Permission, require_permission
from app.models.system_settings import SystemSettings
from app.schemas.booking import INT4_MAX, INT4_MIN
from app.schemas.roster import RosterSlot
from app.services.roster import get_roster

router = APIRouter(prefix="/admin/bookings", tags=["admin-bookings"])


@router.get(
    "/roster",
    response_model=RosterSlot,
    dependencies=[Depends(require_permission(Permission.VIEW_BOOKINGS))],
    responses=UNAUTHENTICATED_RESPONSE
    | {
        403: {"description": "`FORBIDDEN`: students never see rosters."},
        404: {"description": "`NOT_FOUND`: unknown court, or `start` is not a slot start."},
    },
    summary="Who is playing in one court's slot",
)
async def read_roster(
    settings: Annotated[SystemSettings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
    now: Annotated[datetime, Depends(get_now)],
    response: Response,
    venue_id: Annotated[int, Query(ge=INT4_MIN, le=INT4_MAX)],
    start: Annotated[
        AwareDatetime,
        Query(description="Slot start in ISO 8601 with a UTC offset: 2026-12-11T16:00:00+05:30."),
    ],
) -> RosterSlot:
    """All staff (``VIEW_BOOKINGS``); View only gets the same data as the admins.

    Players are the slot's ``CONFIRMED`` and ``NO_SHOW`` bookings with name, email, programme
    and admission year. ``start`` must be a slot (or blocked segment) start on that court.
    """
    response.headers["Cache-Control"] = NO_STORE
    return await get_roster(session, venue_id, start, now, settings=settings)
