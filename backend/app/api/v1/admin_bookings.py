"""Staff booking views under ``/admin/bookings`` (api-design.md "Today & Bookings").

``GET /admin/bookings/today`` (#63) and ``GET /admin/bookings/roster`` (#55). The overrides
(#56, #57) and the manual booking add their routes here; each route declares its own permission,
because the views need ``VIEW_BOOKINGS`` and the actions ``MANAGE_BOOKINGS``.
"""

import re
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime, BeforeValidator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_now, get_session, get_settings
from app.api.v1.me import UNAUTHENTICATED_RESPONSE
from app.auth.dependencies import NO_STORE
from app.auth.permissions import Permission, require_permission
from app.models.system_settings import SystemSettings
from app.schemas.booking import INT4_MAX, INT4_MIN
from app.schemas.roster import RosterSlot
from app.schemas.today_board import TodayBoard
from app.services.roster import get_roster
from app.services.today_board import get_today_board

router = APIRouter(prefix="/admin/bookings", tags=["admin-bookings"])

_DATE_QUERY_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _parse_ist_date(value: object) -> date:
    """Accept only an exact ``YYYY-MM-DD`` query value, not Pydantic's epoch coercions."""
    if not isinstance(value, str) or _DATE_QUERY_PATTERN.fullmatch(value) is None:
        raise ValueError("Date must be in YYYY-MM-DD format.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Date must be a valid YYYY-MM-DD date.") from exc


DateQuery = Annotated[date, BeforeValidator(_parse_ist_date)]


@router.get(
    "/today",
    response_model=TodayBoard,
    dependencies=[Depends(require_permission(Permission.VIEW_BOOKINGS))],
    responses=UNAUTHENTICATED_RESPONSE
    | {
        403: {"description": "`FORBIDDEN`: students never see the board."},
        404: {"description": "`NOT_FOUND`: unknown `sport_id`."},
    },
    summary="Today board: every court and slot of a date with counts and players",
)
async def read_today_board(
    settings: Annotated[SystemSettings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
    now: Annotated[datetime, Depends(get_now)],
    response: Response,
    date: Annotated[
        DateQuery | None, Query(description="IST date (YYYY-MM-DD); defaults to today.")
    ] = None,
    sport_id: Annotated[
        int | None, Query(ge=INT4_MIN, le=INT4_MAX, description="Only this sport's courts.")
    ] = None,
) -> TodayBoard:
    """All staff (``VIEW_BOOKINGS``); View only gets the same data as the admins.

    Each court's slots carry the counts and full player details of ``GET /admin/bookings/roster``;
    the board response is sufficient for the roster panel and mobile sheet without another call.
    Any date is allowed; there is no name search (the page filters ``players`` itself).
    """
    response.headers["Cache-Control"] = NO_STORE
    return await get_today_board(session, settings, now, day=date, sport_id=sport_id)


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
