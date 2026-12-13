"""Standardized API error codes, ApiError exception, and FastAPI exception handlers.

The contract lives in docs/04-engineering/error-handling.md; `ErrorCode` and `ERROR_STATUS`
hold exactly the documented codes and statuses (a unit test parses the doc to enforce it).
"""

import logging
from collections.abc import Mapping
from enum import StrEnum
from http import HTTPStatus
from types import MappingProxyType
from typing import Any, Final
from uuid import uuid4

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import mark_exception_logged
from app.core.request_id import REQUEST_ID_HEADER, get_request_id, request_id_var

logger = logging.getLogger(__name__)

GENERIC_SERVER_ERROR_MESSAGE: Final = "Something went wrong. Please try again."
VALIDATION_ERROR_MESSAGE: Final = "Some details are not valid."
_UNHANDLED_LOGGED_SCOPE_KEY = "_unhandled_exception_logged"


class ErrorCode(StrEnum):
    """Canonical API error codes; the set equals the list in error-handling.md."""

    UNAUTHENTICATED = "UNAUTHENTICATED"
    DOMAIN_RESTRICTED = "DOMAIN_RESTRICTED"
    ACCOUNT_UNVERIFIED = "ACCOUNT_UNVERIFIED"
    CSRF_FAILED = "CSRF_FAILED"
    FEATURE_DISABLED = "FEATURE_DISABLED"
    FORBIDDEN = "FORBIDDEN"
    FORBIDDEN_ROLE = "FORBIDDEN_ROLE"
    NOT_FOUND = "NOT_FOUND"
    INVALID_WINDOW = "INVALID_WINDOW"
    CANCELLATION_WINDOW_CLOSED = "CANCELLATION_WINDOW_CLOSED"
    INVALID_OVERRIDE = "INVALID_OVERRIDE"
    NO_SHOW_TOO_EARLY = "NO_SHOW_TOO_EARLY"
    INVALID_SETTINGS = "INVALID_SETTINGS"
    INVALID_ONBOARDING = "INVALID_ONBOARDING"
    VERIFICATION_EXPIRY_REQUIRED = "VERIFICATION_EXPIRY_REQUIRED"
    INVALID_BLOCK_RANGE = "INVALID_BLOCK_RANGE"
    INVALID_ID_CARD_FILE = "INVALID_ID_CARD_FILE"
    QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
    ALREADY_BOOKED_THIS_SLOT = "ALREADY_BOOKED_THIS_SLOT"
    SLOT_FULL = "SLOT_FULL"
    SLOT_UNAVAILABLE = "SLOT_UNAVAILABLE"
    SPORT_INACTIVE = "SPORT_INACTIVE"
    DUPLICATE_RESOURCE = "DUPLICATE_RESOURCE"
    ALREADY_STAFF = "ALREADY_STAFF"
    LAST_SUPER_ADMIN = "LAST_SUPER_ADMIN"
    INVALID_STATUS_TRANSITION = "INVALID_STATUS_TRANSITION"
    ID_PHOTOS_CHANGED = "ID_PHOTOS_CHANGED"
    RATE_LIMITED = "RATE_LIMITED"
    # Framework-level codes (emitted by the exception handlers below).
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    SERVER_ERROR = "SERVER_ERROR"


ERROR_STATUS: Final[Mapping[ErrorCode, int]] = MappingProxyType(
    {
        ErrorCode.UNAUTHENTICATED: 401,
        ErrorCode.DOMAIN_RESTRICTED: 403,
        ErrorCode.ACCOUNT_UNVERIFIED: 403,
        ErrorCode.CSRF_FAILED: 403,
        ErrorCode.FEATURE_DISABLED: 403,
        ErrorCode.FORBIDDEN: 403,
        ErrorCode.FORBIDDEN_ROLE: 403,
        ErrorCode.NOT_FOUND: 404,
        ErrorCode.INVALID_WINDOW: 400,
        ErrorCode.CANCELLATION_WINDOW_CLOSED: 400,
        ErrorCode.INVALID_OVERRIDE: 400,
        ErrorCode.NO_SHOW_TOO_EARLY: 400,
        ErrorCode.INVALID_SETTINGS: 400,
        ErrorCode.INVALID_ONBOARDING: 400,
        ErrorCode.VERIFICATION_EXPIRY_REQUIRED: 400,
        ErrorCode.INVALID_BLOCK_RANGE: 400,
        ErrorCode.INVALID_ID_CARD_FILE: 400,
        ErrorCode.QUOTA_EXCEEDED: 409,
        ErrorCode.ALREADY_BOOKED_THIS_SLOT: 409,
        ErrorCode.SLOT_FULL: 409,
        ErrorCode.SLOT_UNAVAILABLE: 409,
        ErrorCode.SPORT_INACTIVE: 409,
        ErrorCode.DUPLICATE_RESOURCE: 409,
        ErrorCode.ALREADY_STAFF: 409,
        ErrorCode.LAST_SUPER_ADMIN: 409,
        ErrorCode.INVALID_STATUS_TRANSITION: 409,
        ErrorCode.ID_PHOTOS_CHANGED: 409,
        ErrorCode.RATE_LIMITED: 429,
        ErrorCode.METHOD_NOT_ALLOWED: 405,
        ErrorCode.VALIDATION_ERROR: 422,
        ErrorCode.SERVICE_UNAVAILABLE: 503,
        ErrorCode.SERVER_ERROR: 500,
    }
)
"""Documented HTTP status for each code (error-handling.md)."""

# Framework HTTPException statuses with a dedicated code; any other 4xx -> VALIDATION_ERROR,
# any other 5xx -> SERVER_ERROR (status code kept).
_HTTP_STATUS_CODES: Final[Mapping[int, ErrorCode]] = MappingProxyType(
    {
        status.HTTP_401_UNAUTHORIZED: ErrorCode.UNAUTHENTICATED,
        status.HTTP_403_FORBIDDEN: ErrorCode.FORBIDDEN,
        status.HTTP_404_NOT_FOUND: ErrorCode.NOT_FOUND,
        status.HTTP_405_METHOD_NOT_ALLOWED: ErrorCode.METHOD_NOT_ALLOWED,
        status.HTTP_429_TOO_MANY_REQUESTS: ErrorCode.RATE_LIMITED,
        status.HTTP_503_SERVICE_UNAVAILABLE: ErrorCode.SERVICE_UNAVAILABLE,
    }
)
_DEFAULT_MESSAGES: Final[Mapping[ErrorCode, str]] = MappingProxyType(
    {
        ErrorCode.UNAUTHENTICATED: "Please sign in to continue.",
        ErrorCode.FORBIDDEN: "You don't have access to this.",
        ErrorCode.NOT_FOUND: "We couldn't find that.",
        ErrorCode.METHOD_NOT_ALLOWED: "This action isn't allowed here.",
        ErrorCode.RATE_LIMITED: "Too many requests. Please slow down.",
        ErrorCode.VALIDATION_ERROR: "This request could not be processed.",
        ErrorCode.SERVICE_UNAVAILABLE: "The service is temporarily unavailable. Please try again.",
        ErrorCode.SERVER_ERROR: GENERIC_SERVER_ERROR_MESSAGE,
    }
)


class ApiError(Exception):
    """Domain error translated directly into the standard JSON error envelope.

    Usage: ``raise ApiError(409, ErrorCode.SLOT_FULL, "Sorry, that spot just went.")``

    A subclass that must also change the response headers (for example, clear the session
    cookies on a ``401``) overrides ``apply_to_response``; the body stays the standard envelope.
    """

    def __init__(
        self,
        status_code: int,
        error_code: ErrorCode,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.details = details

    def apply_to_response(self, response: Response) -> None:
        """Adjust the error response's headers before it is sent; the default does nothing."""


def current_request_id(request: Request) -> str:
    """Return the active request ID from ContextVar or request.state, generating one if absent."""
    request_id = get_request_id()
    if request_id:
        return request_id
    state_request_id = getattr(request.state, "request_id", None)
    if isinstance(state_request_id, str) and state_request_id:
        return state_request_id
    return uuid4().hex


def build_error_payload(
    error_code: ErrorCode,
    message: str | None = None,
    *,
    details: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Build a JSON body conforming to docs/04-engineering/error-handling.md."""
    resolved_message = (
        message
        if message is not None
        else _DEFAULT_MESSAGES.get(error_code, GENERIC_SERVER_ERROR_MESSAGE)
    )
    payload: dict[str, Any] = {
        "error_code": error_code.value,
        "message": resolved_message,
    }
    if details is not None:
        payload["details"] = details
    if request_id is not None:
        payload["request_id"] = request_id
    return payload


def _error_request_id(request: Request, status_code: int) -> str | None:
    return current_request_id(request) if status_code >= 500 else None


def _unexpected_error_response(request_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=ERROR_STATUS[ErrorCode.SERVER_ERROR],
        content=build_error_payload(
            ErrorCode.SERVER_ERROR,
            GENERIC_SERVER_ERROR_MESSAGE,
            request_id=request_id,
        ),
        headers={REQUEST_ID_HEADER: request_id},
    )


def api_error_response(exc: ApiError, *, request_id: str | None = None) -> JSONResponse:
    """Render ``exc`` as the standard ``{ "error_code", "message" }`` JSON envelope.

    Used by the ``ApiError`` exception handler and by pure ASGI middleware, which runs outside
    FastAPI's exception handling and so cannot raise ``ApiError`` itself. ``request_id`` is added
    to the body when given (the handler passes it for 5xx responses).
    """
    response = JSONResponse(
        status_code=exc.status_code,
        content=build_error_payload(
            exc.error_code,
            exc.message,
            details=exc.details,
            request_id=request_id,
        ),
    )
    exc.apply_to_response(response)
    return response


async def _handle_api_error(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, ApiError):
        return await _handle_unexpected_exception(request, exc)
    return api_error_response(exc, request_id=_error_request_id(request, exc.status_code))


async def _handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):
        return await _handle_unexpected_exception(request, exc)
    # Keep only loc/msg/type: Pydantic's `input` and `ctx` echo user input (emails, file names).
    sanitized_errors = [
        {
            "loc": list(err.get("loc", ())),
            "msg": str(err.get("msg", "Invalid value")),
            "type": str(err.get("type", "value_error")),
        }
        for err in exc.errors()
    ]
    return JSONResponse(
        status_code=ERROR_STATUS[ErrorCode.VALIDATION_ERROR],
        content=build_error_payload(
            ErrorCode.VALIDATION_ERROR,
            VALIDATION_ERROR_MESSAGE,
            details={"errors": sanitized_errors},
        ),
    )


async def _handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):
        return await _handle_unexpected_exception(request, exc)
    is_server_error = exc.status_code >= 500
    code = _HTTP_STATUS_CODES.get(exc.status_code)
    if code is None:
        code = ErrorCode.SERVER_ERROR if is_server_error else ErrorCode.VALIDATION_ERROR

    # A developer-written 4xx detail is kept; Starlette's bare reason phrase ("Not Found")
    # and every 5xx detail are replaced so nothing internal reaches the client.
    message = _DEFAULT_MESSAGES[code]
    if (
        not is_server_error
        and isinstance(exc.detail, str)
        and exc.detail
        and exc.detail != _reason_phrase(exc.status_code)
    ):
        message = exc.detail

    return JSONResponse(
        status_code=exc.status_code,
        content=build_error_payload(
            code,
            message,
            request_id=_error_request_id(request, exc.status_code),
        ),
        headers=dict(exc.headers) if exc.headers else None,
    )


def _reason_phrase(status_code: int) -> str | None:
    try:
        return HTTPStatus(status_code).phrase
    except ValueError:
        return None


def _log_unexpected_exception(request: Request, exc: Exception, request_id: str) -> None:
    if request.scope.get(_UNHANDLED_LOGGED_SCOPE_KEY):
        return
    request.scope[_UNHANDLED_LOGGED_SCOPE_KEY] = True
    mark_exception_logged(exc)
    token = request_id_var.set(request_id)
    try:
        logger.error("Unhandled server exception", exc_info=exc)
    finally:
        request_id_var.reset(token)


async def _handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
    # Last-resort fallback for exceptions escaping middlewares outside UnhandledExceptionMiddleware.
    request_id = current_request_id(request)
    _log_unexpected_exception(request, exc, request_id)
    return _unexpected_error_response(request_id)


class UnhandledExceptionMiddleware:
    """Catch unhandled HTTP exceptions inside Starlette's ServerErrorMiddleware.

    Starlette always re-raises after running its 500 handler, which makes Uvicorn log a
    second traceback outside RequestIdMiddleware (without `request_id`). Catching here
    inside RequestIdMiddleware/AccessLogMiddleware/CORSMiddleware logs once with
    `request_id`, sends the standard 500 envelope (preserving CORS and X-Request-ID
    headers), and avoids duplicate Uvicorn tracebacks.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False
        response_complete = False

        async def send_wrapper(message: Message) -> None:
            nonlocal response_started, response_complete
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                response_complete = True

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            request = Request(scope)
            request_id = current_request_id(request)
            _log_unexpected_exception(request, exc, request_id)
            if not response_started:
                response = _unexpected_error_response(request_id)
                await response(scope, receive, send)
                return
            if response_complete:
                # Intentional trade-off: the response (including BackgroundTasks completion)
                # is already finished, so returning after logging prevents Uvicorn from emitting
                # a duplicate traceback without `request_id` (outer ASGI wrappers will not see it).
                return
            # Mid-stream failure: re-raise so Uvicorn aborts/closes the partial HTTP stream
            # instead of terminating cleanly; `_DuplicateUvicornErrorFilter` suppresses the
            # duplicate `uvicorn.error` traceback since `exc` was already logged above.
            raise


async def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
    """Build the standard error envelope for ``exc`` (for handlers registered elsewhere).

    Unlike ``api_error_response()``, it takes the request, so a 5xx body carries its request ID.
    """
    return await _handle_api_error(request, exc)


async def unexpected_error_response(request: Request, exc: Exception) -> JSONResponse:
    """Log ``exc`` at ERROR and build the generic ``500 SERVER_ERROR`` envelope."""
    return await _handle_unexpected_exception(request, exc)


def register_exception_handlers(app: FastAPI) -> None:
    """Attach standardized JSON error handlers to the FastAPI application."""
    app.add_exception_handler(ApiError, _handle_api_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(Exception, _handle_unexpected_exception)
