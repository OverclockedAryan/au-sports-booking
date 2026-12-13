"""Session JWT and signed double-submit CSRF cookies (docs/03-architecture/auth.md).

The session is a stateless HS256 JWT in the ``HttpOnly`` ``au_session`` cookie. It carries only
the user id, its times and a random ``jti``: role and verification status are read from the
database on every request (``app.auth.dependencies.get_current_user``).

The readable ``csrf_token`` cookie is ``"{nonce}.{sig}"`` where ``sig`` is an HMAC over the
session's ``jti`` and the nonce, so a ``csrf_token`` planted on its own by a sibling
``*.ahduni.edu.in`` site does not work with the user's real session. A sibling planting a whole
session of its own is handled by refusing duplicate ``au_session`` cookies (auth.md, "Cookies
planted by sibling sites"). ``app.middleware.csrf`` checks the token on every mutation
(``verify_csrf_token``). ``GET /me`` gives a valid session a usable ``csrf_token`` again when
the browser lost it (``ensure_csrf_cookie``), so the SPA's one CSRF retry can recover.
"""

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final
from uuid import UUID, uuid4

import jwt
from starlette.requests import Request
from starlette.responses import Response

from app.core.config import AppConfig
from app.core.time import now_utc
from app.models.user import User

SESSION_COOKIE: Final = "au_session"
CSRF_COOKIE: Final = "csrf_token"

JWT_ALGORITHM: Final = "HS256"
SESSION_TOKEN_TYPE: Final = "session"  # noqa: S105 (the "typ" claim, not a secret)
# Allowed clock skew when checking ``exp`` and ``iat``.
JWT_LEEWAY_SECONDS: Final = 30
_REQUIRED_CLAIMS: Final = ["sub", "iat", "exp", "jti"]

_CSRF_KEY_LABEL: Final = b"csrf"
_CSRF_NONCE_BYTES: Final = 32
# A real token is 43 + 1 + 43 characters; anything far longer is not worth hashing.
_CSRF_MAX_LENGTH: Final = 256


@dataclass(frozen=True, slots=True)
class SessionClaims:
    """The verified claims of a session token."""

    user_id: UUID
    jti: str
    issued_at: datetime
    expires_at: datetime


def _jwt_key(config: AppConfig) -> bytes:
    return config.JWT_SECRET.get_secret_value().encode("utf-8")


def create_session_token(user_id: UUID, config: AppConfig) -> tuple[str, str]:
    """Sign a new session JWT for ``user_id``; return ``(token, jti)``.

    Claims: ``sub`` (user UUID), ``iat``, ``exp = iat + JWT_EXPIRE_MINUTES``, ``jti`` (random
    UUID4 hex) and ``typ = "session"``. No role, status, email or name.
    """
    issued_at = int(now_utc().timestamp())
    jti = uuid4().hex
    payload = {
        "sub": str(user_id),
        "iat": issued_at,
        "exp": issued_at + config.JWT_EXPIRE_MINUTES * 60,
        "jti": jti,
        "typ": SESSION_TOKEN_TYPE,
    }
    token = jwt.encode(payload, _jwt_key(config), algorithm=JWT_ALGORITHM)
    return token, jti


def decode_session_token(token: str, config: AppConfig) -> SessionClaims | None:
    """Verify a session JWT and return its claims, or ``None`` for any invalid token.

    Only ``HS256`` is accepted (``alg=none`` and every other algorithm are refused); ``sub``,
    ``iat``, ``exp`` and ``jti`` are required, ``typ`` must be ``"session"``, and ``exp``/``iat``
    are checked with a 30-second leeway.
    """
    try:
        payload = jwt.decode(
            token,
            _jwt_key(config),
            algorithms=[JWT_ALGORITHM],
            options={"require": _REQUIRED_CLAIMS},
            leeway=JWT_LEEWAY_SECONDS,
        )
        if payload.get("typ") != SESSION_TOKEN_TYPE:
            return None
        jti = payload["jti"]
        if not isinstance(jti, str) or not jti:
            return None
        return SessionClaims(
            user_id=UUID(payload["sub"]),
            jti=jti,
            issued_at=datetime.fromtimestamp(int(payload["iat"]), tz=UTC),
            expires_at=datetime.fromtimestamp(int(payload["exp"]), tz=UTC),
        )
    except (jwt.PyJWTError, TypeError, ValueError, OverflowError, OSError):
        # PyJWTError: bad signature, algorithm, format, expiry or missing claim.
        # The rest: a non-UUID ``sub`` or out-of-range times.
        return None


def _csrf_signature(jti: str, nonce: str, config: AppConfig) -> str:
    """``base64url(HMAC-SHA256(key=HMAC-SHA256(JWT_SECRET, "csrf"), msg=f"{jti}.{nonce}"))``."""
    key = hmac.new(_jwt_key(config), _CSRF_KEY_LABEL, hashlib.sha256).digest()
    mac = hmac.new(key, f"{jti}.{nonce}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode("ascii")


def new_csrf_token(jti: str, config: AppConfig) -> str:
    """Return a new CSRF token ``"{nonce}.{sig}"`` bound to the session ``jti``."""
    nonce = secrets.token_urlsafe(_CSRF_NONCE_BYTES)
    return f"{nonce}.{_csrf_signature(jti, nonce, config)}"


def verify_csrf_token(token: str, jti: str, config: AppConfig) -> bool:
    """True only if ``token`` was made by ``new_csrf_token`` for this ``jti`` and secret."""
    if not token or not jti or len(token) > _CSRF_MAX_LENGTH or not token.isascii():
        return False
    nonce, separator, signature = token.partition(".")
    if not separator or not nonce or not signature:
        return False
    expected = _csrf_signature(jti, nonce, config)
    return hmac.compare_digest(expected.encode("ascii"), signature.encode("ascii"))


def _set_csrf_cookie(response: Response, config: AppConfig, *, value: str, max_age: int) -> None:
    # Not HttpOnly: the SPA copies it into the X-CSRF-Token header. Host-only, SameSite=lax.
    response.set_cookie(
        CSRF_COOKIE,
        value,
        max_age=max_age,
        path="/",
        secure=config.COOKIE_SECURE,
        httponly=False,
        samesite="lax",
    )


def _set_session_cookies(
    response: Response, config: AppConfig, *, session_value: str, csrf_value: str, max_age: int
) -> None:
    # No Domain attribute: both cookies are host-only. Starlette writes SameSite=lax.
    response.set_cookie(
        SESSION_COOKIE,
        session_value,
        max_age=max_age,
        path="/",
        secure=config.COOKIE_SECURE,
        httponly=True,
        samesite="lax",
    )
    _set_csrf_cookie(response, config, value=csrf_value, max_age=max_age)


def issue_session(response: Response, user: User, config: AppConfig) -> None:
    """Set a new ``au_session`` JWT and a matching ``csrf_token`` cookie on ``response``.

    Every call makes a new ``jti`` and CSRF token, replacing the old cookies (sign-in rotation,
    which prevents session fixation). There is no sliding refresh: the session ends at ``exp``.
    """
    token, jti = create_session_token(user.id, config)
    _set_session_cookies(
        response,
        config,
        session_value=token,
        csrf_value=new_csrf_token(jti, config),
        max_age=config.JWT_EXPIRE_MINUTES * 60,
    )


def clear_session(response: Response, config: AppConfig) -> None:
    """Expire both cookies (``Max-Age=0``) with the same ``Path``, ``SameSite`` and ``Secure``."""
    _set_session_cookies(response, config, session_value="", csrf_value="", max_age=0)


def ensure_csrf_cookie(request: Request, response: Response, config: AppConfig) -> None:
    """Re-issue ``csrf_token`` when the request's session is valid but its token is not.

    Called by ``GET /me`` after the user was loaded, so the session cookie is known to be valid
    and single. A missing token, or one not signed for this session's ``jti`` (lost, cleared by
    another tab, planted by a sibling site), is replaced by a new one for the same ``jti`` that
    expires with the session. The session cookie itself is never touched (no sliding refresh);
    a valid token is left as it is.
    """
    claims = decode_session_token(request.cookies.get(SESSION_COOKIE, ""), config)
    if claims is None:
        return
    current = request.cookies.get(CSRF_COOKIE, "")
    if verify_csrf_token(current, claims.jti, config):
        return
    remaining = int((claims.expires_at - now_utc()).total_seconds())
    if remaining <= 0:
        return  # inside the JWT leeway: the session is about to end, nothing to recover
    _set_csrf_cookie(response, config, value=new_csrf_token(claims.jti, config), max_age=remaining)
