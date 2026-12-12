"""FastAPI dependencies that resolve the signed-in user from the session cookie."""

import logging
from typing import Annotated, Final

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.api.deps import get_app_config
from app.auth.session import SESSION_COOKIE, clear_session, decode_session_token
from app.core.config import AppConfig
from app.core.errors import ApiError, ErrorCode
from app.db.session import get_session
from app.models.user import User

logger = logging.getLogger(__name__)

SESSION_ENDED_MESSAGE: Final = "Your session has ended. Please sign in again."
NO_STORE: Final = "no-store"


class SessionEndedError(ApiError):
    """``401 UNAUTHENTICATED`` that also expires the ``au_session`` and ``csrf_token`` cookies."""

    def __init__(self, config: AppConfig) -> None:
        super().__init__(401, ErrorCode.UNAUTHENTICATED, SESSION_ENDED_MESSAGE)
        self._config = config

    def apply_to_response(self, response: Response) -> None:
        clear_session(response, self._config)
        response.headers["Cache-Control"] = NO_STORE


def _session_cookie_count(request: Request) -> int:
    """Count ``au_session`` cookies across every raw ``Cookie`` header of the request.

    ``request.cookies`` keeps only the last cookie of a name, so it cannot show that a second
    ``au_session`` (for example one a sibling ``*.ahduni.edu.in`` site set with
    ``Domain=ahduni.edu.in``) is shadowing ours. Splitting mirrors Starlette's cookie parser.
    """
    count = 0
    for header_name, header_value in request.scope["headers"]:
        if header_name.lower() != b"cookie":
            continue
        for chunk in header_value.decode("latin-1").split(";"):
            name, separator, _ = chunk.partition("=")
            if separator and name.strip() == SESSION_COOKIE:
                count += 1
    return count


async def get_current_user(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    config: Annotated[AppConfig, Depends(get_app_config)],
) -> User:
    """Return the signed-in ``User``, loaded from PostgreSQL on every request.

    Role and ``verification_status`` therefore always reflect the database, never the token. A
    missing, invalid or expired cookie, more than one ``au_session`` cookie, or a token for a user
    that no longer exists raises ``401 UNAUTHENTICATED`` and the response clears both (host-only)
    session cookies.
    """
    if _session_cookie_count(request) > 1:
        # Which copy is ours can't be told apart, so neither is trusted (no login CSRF).
        logger.warning("Refused a request carrying more than one session cookie")
        raise SessionEndedError(config)
    token = request.cookies.get(SESSION_COOKIE)
    claims = decode_session_token(token, config) if token else None
    if claims is None:
        raise SessionEndedError(config)
    # populate_existing: re-read the row even if this session already holds the object.
    user = await session.get(User, claims.user_id, populate_existing=True)
    if user is None:
        raise SessionEndedError(config)
    # Read by AccessLogMiddleware for the ``user_id`` field of the app.access line.
    request.state.user_id = str(user.id)
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
"""Endpoint parameter type for the signed-in user: ``async def handler(user: CurrentUser)``."""
