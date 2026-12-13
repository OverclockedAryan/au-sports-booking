"""Google sign-in: verify the ID token, apply the AU account rules, find or create the user.

docs/03-architecture/auth.md steps 1-3. The route (``POST /auth/google``) then starts the
session and returns the ``GET /me`` body.
"""

import logging
from collections.abc import Collection
from enum import StrEnum
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.auth.dependencies import NO_STORE
from app.auth.google import (
    GoogleIdentity,
    GoogleTokenVerifier,
    GoogleUnavailableError,
    InvalidGoogleTokenError,
)
from app.core.errors import ERROR_STATUS, ApiError, ErrorCode
from app.core.time import now_utc
from app.models.enums import Role, VerificationStatus
from app.models.user import User, normalize_email
from app.repositories import users as users_repo
from app.services.audit import AuditAction, AuditTarget, record_audit

__all__ = [
    "AU_EMAIL_DOMAIN",
    "DOMAIN_RESTRICTED_MESSAGE",
    "FULL_NAME_MAX_LENGTH",
    "SIGN_IN_FAILED_MESSAGE",
    "SIGN_IN_UNAVAILABLE_MESSAGE",
    "SUPER_ADMIN_EMAILS_SOURCE",
    "SignInOutcome",
    "full_name_from_identity",
    "is_au_account",
    "resolve_new_user_role",
    "sign_in_with_google",
]

logger = logging.getLogger(__name__)

AU_EMAIL_DOMAIN: Final = "ahduni.edu.in"
FULL_NAME_MAX_LENGTH: Final = 200  # users.full_name is VARCHAR(200)
SUPER_ADMIN_EMAILS_SOURCE: Final = "SUPER_ADMIN_EMAILS"  # audit details.source of a bootstrap

SIGN_IN_FAILED_MESSAGE: Final = "Your Google sign-in didn't work. Please try again."
DOMAIN_RESTRICTED_MESSAGE: Final = "Please sign in with your @ahduni.edu.in account."
SIGN_IN_UNAVAILABLE_MESSAGE: Final = "The service is temporarily unavailable. Please try again."

_LOG_MESSAGE: Final = "Google sign-in"


class SignInOutcome(StrEnum):
    """The ``outcome`` field of the one log line written per sign-in attempt."""

    OK = "ok"
    INVALID_TOKEN = "invalid_token"  # noqa: S105 (an outcome name, not a secret)
    EMAIL_UNVERIFIED = "email_unverified"
    DOMAIN_RESTRICTED = "domain_restricted"
    GOOGLE_UNAVAILABLE = "google_unavailable"


class SignInError(ApiError):
    """A refused or failed sign-in; the error response is never cached, like every auth reply.

    It sets no cookies, so a failed attempt leaves any existing session cookies as they were.
    """

    def __init__(self, error_code: ErrorCode, message: str) -> None:
        super().__init__(ERROR_STATUS[error_code], error_code, message)

    def apply_to_response(self, response: Response) -> None:
        response.headers["Cache-Control"] = NO_STORE


def is_au_account(email: str, hosted_domain: str | None) -> bool:
    """True only for ``<local>@ahduni.edu.in`` (any case) with ``hd`` exactly ``ahduni.edu.in``.

    The email needs exactly one ``@``, a non-empty local part, only printable ASCII and no
    whitespace anywhere, and the domain ``ahduni.edu.in`` once lowercased. AU Workspace usernames
    are ASCII; anything else (for example the Kelvin sign, which lowercases to ``k``, so it would
    sign in to another person's row) is refused.
    ``x@ahduni.edu.in.evil.com``, ``x@sub.ahduni.edu.in``, ``x@evil.com@ahduni.edu.in``,
    ``" x@ahduni.edu.in"``, a NUL, control, zero-width or lone-surrogate character (PostgreSQL
    cannot store some of them), a missing or different ``hd`` and an empty local part all fail.
    """
    if (
        email.count("@") != 1
        or not email.isascii()
        or not email.isprintable()
        or any(char.isspace() for char in email)
    ):
        return False
    local, _, domain = email.partition("@")
    return bool(local) and domain.lower() == AU_EMAIL_DOMAIN and hosted_domain == AU_EMAIL_DOMAIN


def _storable(text: str) -> str:
    """``text`` without NUL and lone surrogates, which a PostgreSQL ``text`` value cannot hold."""
    return "".join(char for char in text if char != "\x00" and not "\ud800" <= char <= "\udfff")


def full_name_from_identity(identity: GoogleIdentity) -> str:
    """The name stored for a new user (or a pre-created staff row that has none).

    Google's ``name``, else ``given_name + " " + family_name``, else the email's local part;
    without the characters PostgreSQL text cannot hold (NUL, lone surrogates), trimmed and cut
    to 200 characters.
    """
    given_and_family = " ".join(
        part.strip() for part in (identity.given_name, identity.family_name) if part
    )
    local_part = normalize_email(identity.email).partition("@")[0]
    for candidate in (identity.name or "", given_and_family, local_part):
        name = _storable(candidate).strip()
        if name:
            return name[:FULL_NAME_MAX_LENGTH].rstrip()
    return local_part[:FULL_NAME_MAX_LENGTH]


def resolve_new_user_role(email: str, super_admin_emails: Collection[str] = ()) -> Role:
    """The role a first sign-in creates for ``email`` (lowercase).

    ``super_admin`` for an address in ``super_admin_emails`` (``SUPER_ADMIN_EMAILS``, already
    lowercase), otherwise ``student``. It is called only when no row exists, so the list never
    re-applies to an existing row and a role set on Staff & roles is never overwritten.
    """
    return Role.SUPER_ADMIN if normalize_email(email) in super_admin_emails else Role.STUDENT


def _initial_verification_status(role: Role) -> VerificationStatus:
    # Staff rows are always APPROVED (ck_users_staff_always_approved); students start PENDING.
    return VerificationStatus.PENDING if role == Role.STUDENT else VerificationStatus.APPROVED


def _root_cause_name(exc: BaseException) -> str:
    while exc.__cause__ is not None:
        exc = exc.__cause__
    return type(exc).__name__


def _log_refused(outcome: SignInOutcome) -> None:
    # Never the token, the claims or the email.
    logger.warning(_LOG_MESSAGE, extra={"outcome": outcome.value})


async def _verify(verifier: GoogleTokenVerifier, id_token: str) -> GoogleIdentity:
    try:
        return await verifier.verify(id_token)
    except InvalidGoogleTokenError:
        _log_refused(SignInOutcome.INVALID_TOKEN)
        raise SignInError(ErrorCode.UNAUTHENTICATED, SIGN_IN_FAILED_MESSAGE) from None
    except GoogleUnavailableError as exc:
        # Our own fixed reason and the root exception's class: no URLs, bodies or token text.
        logger.error(
            _LOG_MESSAGE,
            extra={
                "outcome": SignInOutcome.GOOGLE_UNAVAILABLE.value,
                "reason": str(exc),
                "error": _root_cause_name(exc),
            },
        )
        raise SignInError(ErrorCode.SERVICE_UNAVAILABLE, SIGN_IN_UNAVAILABLE_MESSAGE) from None


async def _find_or_create_user(
    session: AsyncSession,
    email: str,
    identity: GoogleIdentity,
    super_admin_emails: Collection[str] = (),
) -> tuple[User, bool]:
    """Return ``(user, created)`` for ``email`` (lowercase), inside the caller's transaction."""
    now = now_utc()
    role = resolve_new_user_role(email, super_admin_emails)
    # ON CONFLICT DO NOTHING does not lock the winning invite. It can be
    # withdrawn before our locking read. Retry once with a fresh READ COMMITTED
    # snapshot; repeated churn should yield a retryable response, not a 500.
    for _ in range(2):
        new_id = await users_repo.insert_user_if_absent(
            session,
            email=email,
            full_name=full_name_from_identity(identity),
            role=role,
            verification_status=_initial_verification_status(role),
            last_sign_in_at=now,
        )
        user = await users_repo.get_user_by_email(session, email, for_no_key_update=True)
        if user is not None:
            break
    else:
        raise SignInError(ErrorCode.SERVICE_UNAVAILABLE, SIGN_IN_UNAVAILABLE_MESSAGE)
    if new_id is None:
        # Returning user, or a staff row added on Staff & roles: keep the role and status.
        if not (user.full_name or "").strip():
            user.full_name = full_name_from_identity(identity)
        user.last_sign_in_at = now
    elif user.role == Role.SUPER_ADMIN:
        # Only a brand-new row can be bootstrapped (the list is never re-checked afterwards), so
        # a new super_admin row here came from SUPER_ADMIN_EMAILS. The audit row commits or rolls
        # back with the user row.
        await record_audit(
            session,
            actor=user,
            action=AuditAction.STAFF_BOOTSTRAPPED,
            target_type=AuditTarget.USER,
            target_id=user.id,
            after={"role": Role.SUPER_ADMIN},
            extra={"source": SUPER_ADMIN_EMAILS_SOURCE},
        )
    return user, new_id is not None


async def sign_in_with_google(
    session: AsyncSession,
    verifier: GoogleTokenVerifier,
    id_token: str,
    super_admin_emails: Collection[str] = (),
) -> User:
    """Verify ``id_token``, check it is an AU account, and find or create its ``users`` row.

    Commits the row before returning it. Raises ``SignInError``: ``401 UNAUTHENTICATED`` for a
    token that is not valid or an unverified email, ``403 DOMAIN_RESTRICTED`` for any account
    that is not ``@ahduni.edu.in`` with ``hd = ahduni.edu.in``, and ``503 SERVICE_UNAVAILABLE``
    when Google's certificates cannot be fetched. Nothing is written for a refused attempt.

    ``super_admin_emails`` is ``SUPER_ADMIN_EMAILS``: an email in it becomes a ``super_admin`` only
    when no row exists yet (with a ``STAFF_BOOTSTRAPPED`` audit row); existing rows are untouched.
    """
    identity = await _verify(verifier, id_token)
    if not identity.email_verified:
        _log_refused(SignInOutcome.EMAIL_UNVERIFIED)
        raise SignInError(ErrorCode.UNAUTHENTICATED, SIGN_IN_FAILED_MESSAGE)
    if not is_au_account(identity.email, identity.hosted_domain):
        _log_refused(SignInOutcome.DOMAIN_RESTRICTED)
        raise SignInError(ErrorCode.DOMAIN_RESTRICTED, DOMAIN_RESTRICTED_MESSAGE)

    user, created = await _find_or_create_user(
        session, normalize_email(identity.email), identity, super_admin_emails
    )
    await session.commit()
    logger.info(
        _LOG_MESSAGE,
        extra={
            "outcome": SignInOutcome.OK.value,
            "user_id": str(user.id),
            "role": user.role.value,
            "new_user": created,
        },
    )
    return user
