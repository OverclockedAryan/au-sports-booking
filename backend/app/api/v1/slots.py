"""Student booking reads: ``GET /sports`` and ``GET /slots`` (api-design.md "Student Booking")."""

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_now, get_settings
from app.api.v1.me import UNAUTHENTICATED_RESPONSE
from app.auth.dependencies import NO_STORE, CurrentUser
from app.db.session import get_session
from app.models.system_settings import SystemSettings
from app.schemas.booking import SlotGridOut, SportOut
from app.services.slot_grid import get_slot_grid, list_sports

router = APIRouter(tags=["booking"])

# ``sports.id`` is a PostgreSQL INTEGER. A value it cannot hold is a validation error (422), not a
# driver overflow (500); any other unknown id is 404 NOT_FOUND.
PG_INT_MIN = -(2**31)
PG_INT_MAX = 2**31 - 1


@router.get(
    "/sports",
    response_model=list[SportOut],
    responses=UNAUTHENTICATED_RESPONSE,
    summary="Active sports with their overrides and active courts",
)
async def read_sports(
    _user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    response: Response,
) -> list[SportOut]:
    """Any signed-in user; ``401 UNAUTHENTICATED`` otherwise. Sports ordered by name."""
    response.headers["Cache-Control"] = NO_STORE
    return await list_sports(session)


@router.get(
    "/slots",
    response_model=SlotGridOut,
    responses=UNAUTHENTICATED_RESPONSE
    | {
        400: {"description": "`INVALID_WINDOW`: `date` is outside the booking window."},
        404: {"description": "`NOT_FOUND`: unknown or inactive `sport_id`."},
    },
    summary="Availability grid of one sport for one date (counts only)",
)
async def read_slots(
    user: CurrentUser,
    settings: Annotated[SystemSettings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
    now: Annotated[datetime, Depends(get_now)],
    response: Response,
    sport_id: Annotated[int, Query(ge=PG_INT_MIN, le=PG_INT_MAX)],
    date: Annotated[date | None, Query(description="IST date; defaults to today.")] = None,
) -> SlotGridOut:
    """Any signed-in user, including students not yet approved. Never says who booked."""
    response.headers["Cache-Control"] = NO_STORE
    return await get_slot_grid(session, settings, user, sport_id, date, now)
