"""The signed-in user's own endpoints under ``/me`` (api-design.md "Health & Auth").

``POST /me/onboarding`` (#35) takes the programme, admission year, consent and the two ID card
photos as ``multipart/form-data``.
"""

from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException

from app.api.deps import get_app_config, get_session, get_settings
from app.auth.dependencies import NO_STORE, SESSION_ENDED_MESSAGE, CurrentUser
from app.auth.permissions import require_roles
from app.auth.session import ensure_csrf_cookie
from app.core.config import AppConfig
from app.core.errors import ApiError, ErrorCode
from app.models.enums import Role
from app.models.system_settings import SystemSettings
from app.models.user import User
from app.schemas.me import MeResponse
from app.services.id_card_images import MAX_FILE_BYTES
from app.services.me import build_me_response
from app.services.onboarding import submit_onboarding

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
    config: Annotated[AppConfig, Depends(get_app_config)],
    request: Request,
    response: Response,
) -> MeResponse:
    """Who is signed in, where the app should route them and what it may show.

    Any signed-in user; ``401 UNAUTHENTICATED`` otherwise. The user and the settings row are read
    from PostgreSQL on every request and the response is never cached (``no-store``). A missing or
    unusable ``csrf_token`` cookie is re-issued for the current session, so the SPA's retry after
    ``403 CSRF_FAILED`` can recover (#84).
    """
    response.headers["Cache-Control"] = NO_STORE
    ensure_csrf_cookie(request, response, config)
    return await build_me_response(user, settings, session)


# nginx allows 15 MB (client_max_body_size); two 5 MB photos plus form fields fit well inside.
MAX_BODY_BYTES: Final = 2 * MAX_FILE_BYTES + 1024 * 1024
UNREADABLE_FORM_MESSAGE: Final = "We couldn't read that form. Please try again."


# Nine digits always fit PostgreSQL's 4-byte ``integer`` (max 2,147,483,647). A longer value is
# treated as invalid (400), never sent to the database (a DataError, 500) or to ``int()`` (which
# refuses strings of more than about 4,300 digits).
MAX_INT_FIELD_DIGITS: Final = 9


def _int_field(value: object) -> int | None:
    """A form field as an int; ``None`` when absent, not plain digits or longer than 9 digits."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.isascii() and text.isdecimal() and len(text) <= MAX_INT_FIELD_DIGITS:
        return int(text)
    return None


async def _read_photo(value: object, side: str) -> bytes:
    """The bytes of an uploaded file part, reading at most one byte over the 5 MB limit."""
    if not isinstance(value, UploadFile):
        raise ApiError(
            400, ErrorCode.INVALID_ID_CARD_FILE, f"The {side} photo is missing. Please choose one."
        )
    return await value.read(MAX_FILE_BYTES + 1)


@router.post(
    "/onboarding",
    response_model=MeResponse,
    summary="Send programme, admission year, consent and the two ID card photos",
)
async def post_onboarding(
    request: Request,
    user: Annotated[User, Depends(require_roles(Role.STUDENT))],
    settings: Annotated[SystemSettings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
    config: Annotated[AppConfig, Depends(get_app_config)],
    response: Response,
) -> MeResponse:
    """Students only (staff: ``403 FORBIDDEN_ROLE``). Returns the ``GET /me`` body.

    ``multipart/form-data`` with ``program_id``, ``admission_year``, ``consent`` (``true``),
    ``front_image`` and ``back_image``. At most 2 files and 5 fields are parsed. The photos are
    sniffed, re-encoded to WebP and stored privately; the student then waits in the ID queue
    (``PENDING``). ``400 INVALID_ID_CARD_FILE`` / ``400 INVALID_ONBOARDING`` otherwise.
    """
    response.headers["Cache-Control"] = NO_STORE
    declared = request.headers.get("content-length", "")
    if declared.isdecimal() and int(declared) > MAX_BODY_BYTES:
        raise ApiError(
            400,
            ErrorCode.INVALID_ID_CARD_FILE,
            "Your photos are too big. Please use photos under 5 MB each.",
        )
    try:
        form = await request.form(max_files=2, max_fields=5)
    except (MultiPartException, StarletteHTTPException):
        raise ApiError(400, ErrorCode.INVALID_ONBOARDING, UNREADABLE_FORM_MESSAGE) from None
    try:
        front = await _read_photo(form.get("front_image"), "front")
        back = await _read_photo(form.get("back_image"), "back")
        updated = await submit_onboarding(
            session,
            user,
            storage_root=config.ID_CARD_STORAGE_DIR,
            program_id=_int_field(form.get("program_id")),
            admission_year=_int_field(form.get("admission_year")),
            consent=form.get("consent") == "true",
            front=front,
            back=back,
        )
    finally:
        await form.close()
    return await build_me_response(updated, settings, session)
