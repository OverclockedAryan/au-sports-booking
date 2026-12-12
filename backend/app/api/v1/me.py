"""The signed-in user's own endpoints under ``/me`` (api-design.md "Health & Auth").

``POST /me/onboarding`` is added by #34.
"""

from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session, get_settings
from app.auth.dependencies import NO_STORE, SESSION_ENDED_MESSAGE, CurrentUser
from app.core.errors import ErrorCode
from app.models.system_settings import SystemSettings
from app.schemas.me import MeResponse
from app.services.me import build_me_response

router = APIRouter(prefix="/me", tags=["me"])

# OpenAPI only: the 401 body is the standard error envelope (error-handling.md).
UNAUTHENTICATED_RESPONSE: Final[dict[int | str, dict[str, Any]]] = {
    401: {
        "description": "No valid session: missing, invalid, expired or duplicate `au_session` "
        "cookie, or the user no longer exists. Both session cookies are cleared.",
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "required": ["error_code", "message"],
                    "properties": {
                        "error_code": {"type": "string", "enum": [ErrorCode.UNAUTHENTICATED.value]},
                        "message": {"type": "string"},
                    },
                },
                "example": {
                    "error_code": ErrorCode.UNAUTHENTICATED.value,
                    "message": SESSION_ENDED_MESSAGE,
                },
            }
        },
    }
}


@router.get(
    "",
    response_model=MeResponse,
    responses=UNAUTHENTICATED_RESPONSE,
    summary="The signed-in user: role, verification state, permissions and settings",
)
async def read_me(
    # First, so a request without a session gets 401 before anything else is read.
    user: CurrentUser,
    settings: Annotated[SystemSettings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
    response: Response,
) -> MeResponse:
    """Who is signed in, where the app should route them and what it may show.

    Any signed-in user; ``401 UNAUTHENTICATED`` otherwise. The user and the settings row are read
    from PostgreSQL on every request and the response is never cached (``no-store``).
    """
    response.headers["Cache-Control"] = NO_STORE
    return await build_me_response(user, settings, session)
