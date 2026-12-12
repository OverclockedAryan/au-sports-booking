"""Session endpoints under ``/auth`` (api-design.md "Health & Auth").

``POST /auth/google`` (sign-in, which calls ``issue_session``) is added by #24.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.api.deps import get_app_config
from app.auth.session import clear_session
from app.core.config import AppConfig

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Sign out: clear the session and CSRF cookies",
)
async def logout(config: Annotated[AppConfig, Depends(get_app_config)]) -> Response:
    """Expire the ``au_session`` and ``csrf_token`` cookies and return ``204``.

    Idempotent: it answers ``204`` with no session or an invalid one. The stateless JWT itself
    stays valid until ``exp``; staff removal still applies at once because roles come from the DB.
    """
    response = Response(
        status_code=status.HTTP_204_NO_CONTENT, headers={"Cache-Control": "no-store"}
    )
    clear_session(response, config)
    return response
