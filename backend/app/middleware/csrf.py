"""Pure ASGI CSRF protection: ``Origin`` check and signed double-submit token on mutations.

The rules (docs/03-architecture/auth.md, "CSRF and Origin checks") apply to every request the
API receives; no route opts in or out, apart from the one entry in ``TOKEN_EXEMPT_ROUTES``.

1. ``GET``, ``HEAD`` and ``OPTIONS`` pass. Every other method counts as a mutation (deny by
   default): ``POST``, ``PUT``, ``PATCH``, ``DELETE`` and anything unexpected.
2. **Origin check** on every mutation, including sign-in and logout: the ``Origin`` header must
   exactly equal one ``CORS_ORIGINS`` entry. Without ``Origin``, the origin part
   (``scheme://host[:port]``) of ``Referer`` is used instead. Neither header, ``Origin: null``,
   or an unusable ``Referer`` fails.
3. **Token check** on every mutation except ``TOKEN_EXEMPT_ROUTES``, but only when the request
   carries a valid ``au_session`` cookie: ``X-CSRF-Token`` must be present, equal the
   ``csrf_token`` cookie (constant-time compare) and be signed for that session's ``jti``.
4. With no valid session cookie the request continues, so an endpoint that needs a user answers
   ``401 UNAUTHENTICATED`` (the SPA then goes to sign-in) and logout still answers ``204``.

A failure answers ``403 CSRF_FAILED`` in the standard error envelope. The middleware reads only
the headers and never the body, so multipart uploads are checked the same way and reach the
endpoint intact. It sits inside ``CORSMiddleware``: preflight requests are answered by CORS and
never reach it, and its ``403`` still carries the CORS headers for an allowed origin.
"""

import hmac
import logging
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Receive, Scope, Send

from app.auth.session import CSRF_COOKIE, SESSION_COOKIE, decode_session_token, verify_csrf_token
from app.core.config import AppConfig
from app.core.errors import ERROR_STATUS, ApiError, ErrorCode, api_error_response

logger = logging.getLogger(__name__)

SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_HEADER: Final = "X-CSRF-Token"
CSRF_FAILED_MESSAGE: Final = "Please refresh the page and try again."

TOKEN_EXEMPT_ROUTES: Final[frozenset[tuple[str, str]]] = frozenset(
    {("POST", "/api/v1/auth/google")}
)
"""``(method, path)`` pairs that skip the token check, never the Origin check.

Only sign-in: it runs before a session exists, so there is no token to send yet. A test pins
this set; adding to it needs that test, and the docs, updated in the same change.
"""

_REFERER_SCHEMES: Final = frozenset({"http", "https"})

# A refused origin is logged so a CORS_ORIGINS typo can be diagnosed. Only a value shaped like
# scheme://host[:port] is logged (no userinfo, path or query), cut to a sane length; anything
# else a non-browser client sends is logged as a placeholder.
_ORIGIN_SHAPE: Final = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]{0,15}://(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?"
)
_MAX_LOGGED_ORIGIN_CHARS: Final = 100
_MALFORMED_ORIGIN: Final = "(malformed)"


class CsrfFailure(StrEnum):
    """Why a mutation was refused; logged as ``reason`` (never a token or cookie value)."""

    NO_ORIGIN = "no_origin"
    ORIGIN_NOT_ALLOWED = "origin_not_allowed"
    TOKEN_MISSING = "token_missing"  # noqa: S105 (a log reason, not a secret)
    TOKEN_MISMATCH = "token_mismatch"  # noqa: S105 (a log reason, not a secret)
    TOKEN_WRONG_SESSION = "token_wrong_session"  # noqa: S105 (a log reason, not a secret)


@dataclass(frozen=True, slots=True)
class _Refusal:
    reason: CsrfFailure
    origin: str | None = None
    """The refused origin, set only for ``ORIGIN_NOT_ALLOWED``."""


def loggable_origin(origin: str) -> str:
    """Return ``origin`` for the log if it looks like ``scheme://host[:port]``, cut to length."""
    if not _ORIGIN_SHAPE.fullmatch(origin):
        return _MALFORMED_ORIGIN
    return origin[:_MAX_LOGGED_ORIGIN_CHARS]


def _origin_of_referer(referer: str) -> str | None:
    """Return ``scheme://host[:port]`` of an absolute ``http(s)`` URL, or ``None``."""
    try:
        parts = urlsplit(referer)
        port = parts.port  # raises ValueError for a malformed or out-of-range port
    except ValueError:
        return None
    if (
        parts.scheme not in _REFERER_SCHEMES
        or not parts.hostname
        or port == 0
        or parts.username is not None
        or parts.password is not None
    ):
        return None
    return f"{parts.scheme}://{parts.netloc.lower()}"


def request_origin(headers: Headers) -> str | None:
    """Return the origin a request claims to come from, or ``None`` if it gives none.

    ``Origin`` wins when present; ``Origin: null`` (sandboxed frames, some redirects) or a
    repeated header gives ``None`` without looking at ``Referer``. Without ``Origin``, a single
    ``Referer`` supplies its origin part; its path and query are never used.
    """
    origins = headers.getlist("origin")
    if origins:
        if len(origins) != 1 or origins[0] == "null":
            return None
        return origins[0]
    referers = headers.getlist("referer")
    if len(referers) != 1:
        return None
    return _origin_of_referer(referers[0])


class CsrfMiddleware:
    """Refuse cross-site mutations with ``403 CSRF_FAILED`` (rules in the module docstring)."""

    def __init__(self, app: ASGIApp, *, config: AppConfig) -> None:
        self.app = app
        self._config = config
        self._allowed_origins = frozenset(config.CORS_ORIGINS)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in SAFE_METHODS:
            await self.app(scope, receive, send)
            return

        refusal = self._check(scope)
        if refusal is None:
            await self.app(scope, receive, send)
            return

        extra: dict[str, str] = {"reason": refusal.reason.value, "method": scope["method"]}
        if refusal.origin is not None:
            extra["origin"] = loggable_origin(refusal.origin)
        logger.warning("CSRF check failed", extra=extra)
        error = ApiError(
            ERROR_STATUS[ErrorCode.CSRF_FAILED], ErrorCode.CSRF_FAILED, CSRF_FAILED_MESSAGE
        )
        await api_error_response(error)(scope, receive, send)

    def _check(self, scope: Scope) -> _Refusal | None:
        """Return why the mutation must be refused, or ``None`` to let it through."""
        headers = Headers(scope=scope)
        origin = request_origin(headers)
        if origin is None:
            return _Refusal(CsrfFailure.NO_ORIGIN)
        if origin not in self._allowed_origins:
            return _Refusal(CsrfFailure.ORIGIN_NOT_ALLOWED, origin)

        if (scope["method"], scope["path"]) in TOKEN_EXEMPT_ROUTES:
            return None

        # HTTPConnection parses the Cookie header only; it has no access to the body.
        cookies = HTTPConnection(scope).cookies
        session_token = cookies.get(SESSION_COOKIE)
        claims = decode_session_token(session_token, self._config) if session_token else None
        if claims is None:
            # No valid session: the endpoint's auth dependency answers 401 if it needs a user.
            return None

        header_values = headers.getlist(CSRF_HEADER)
        cookie_token = cookies.get(CSRF_COOKIE)
        if len(header_values) != 1 or not header_values[0] or not cookie_token:
            return _Refusal(CsrfFailure.TOKEN_MISSING)
        header_token = header_values[0]
        if not hmac.compare_digest(header_token.encode(), cookie_token.encode()):
            return _Refusal(CsrfFailure.TOKEN_MISMATCH)
        if not verify_csrf_token(header_token, claims.jti, self._config):
            return _Refusal(CsrfFailure.TOKEN_WRONG_SESSION)
        return None
