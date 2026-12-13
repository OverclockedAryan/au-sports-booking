"""Shared validation of the onboarding details: programme, admission year and consent.

Used by ``POST /me/onboarding`` (#35) and the staff correction of programme/year on ID checks
(#42), so both reject the same inputs with the same ``400 INVALID_ONBOARDING``.
"""

import logging
import time
from pathlib import Path
from typing import Final

import anyio.to_thread
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError, ErrorCode
from app.core.time import now_utc, today_ist
from app.models.enums import VerificationStatus
from app.models.program import Program
from app.models.user import User
from app.repositories import programs as programs_repo
from app.repositories import users as users_repo
from app.services.id_card_images import process_id_card_async
from app.services.verification import assert_transition, effective_status
from app.storage.id_cards import delete_id_card, write_id_card

ADMISSION_YEAR_MAX_AGE_YEARS: Final = 10
"""How many years back an admission year is still plausible (api-design.md ``GET /programs``).

It used to be the largest programme length; programmes have no length since ADR-012 (#148), so
it is a plain bound here and never read from any programme. Whether 10 still fits faculty and
staff, who use the same flow, is an open product question.
"""

INVALID_PROGRAM_MESSAGE: Final = "Choose your programme from the list."
# ``programs.id`` is a 4-byte ``integer``: anything outside 1..max is unknown, and is refused here
# rather than sent to PostgreSQL, which would fail with a DataError (a 500).
PROGRAM_ID_MAX: Final = 2_147_483_647
INVALID_ADMISSION_YEAR_MESSAGE: Final = "Choose the year you joined AU."
CONSENT_REQUIRED_MESSAGE: Final = "Please tick the box to agree to us keeping your photos."


class InvalidOnboardingError(ApiError):
    """``400 INVALID_ONBOARDING`` with a message that is safe to show the person."""

    def __init__(self, message: str) -> None:
        super().__init__(400, ErrorCode.INVALID_ONBOARDING, message)


def admission_year_range() -> tuple[int, int]:
    """Allowed admission years as ``(oldest, newest)``: ``today_ist.year - 10`` to this year."""
    this_year = today_ist().year
    return this_year - ADMISSION_YEAR_MAX_AGE_YEARS, this_year


async def validate_onboarding_details(
    session: AsyncSession,
    *,
    program_id: int | None,
    admission_year: int | None,
    consent: bool | None,
    require_consent: bool,
) -> Program:
    """Check programme, admission year and (optionally) consent; return the chosen programme.

    Raises ``InvalidOnboardingError`` (``400 INVALID_ONBOARDING``) when the programme is missing,
    unknown or inactive, the year is outside ``admission_year_range()``, or ``require_consent``
    is set and ``consent`` is not exactly ``True``. A read only: nothing is written or committed.
    """
    program = None
    if (
        program_id is not None
        and not isinstance(program_id, bool)
        and 1 <= program_id <= PROGRAM_ID_MAX
    ):
        program = await programs_repo.get(session, program_id)
    if program is None or not program.is_active:
        raise InvalidOnboardingError(INVALID_PROGRAM_MESSAGE)

    oldest, newest = admission_year_range()
    if (
        admission_year is None
        or isinstance(admission_year, bool)
        or not oldest <= admission_year <= newest
    ):
        raise InvalidOnboardingError(INVALID_ADMISSION_YEAR_MESSAGE)

    if require_consent and consent is not True:
        raise InvalidOnboardingError(CONSENT_REQUIRED_MESSAGE)
    return program


SESSION_ENDED_MESSAGE: Final = "Your session has ended. Please sign in again."
ALREADY_APPROVED_MESSAGE: Final = "Your ID is already approved."
logger = logging.getLogger(__name__)


async def submit_onboarding(
    session: AsyncSession,
    user: User,
    *,
    storage_root: Path,
    program_id: int | None,
    admission_year: int | None,
    consent: bool,
    front: bytes,
    back: bytes,
) -> User:
    """``POST /me/onboarding``: check, re-encode and store both photos, queue the ID check.

    Order: details and caller state (cheap) -> both images re-encoded in memory (nothing written
    if either fails) -> new files written under new random names -> lock the user row
    ``FOR NO KEY UPDATE``, re-check the state, update the row, commit -> delete the previous files
    (best effort; the orphan sweep catches a failure). If the database step fails the new files
    are deleted and the old ones kept. Returns the updated user.
    """
    started = time.monotonic()
    user_id = user.id
    _assert_can_upload(user)
    await validate_onboarding_details(
        session,
        program_id=program_id,
        admission_year=admission_year,
        consent=consent,
        require_consent=True,
    )
    # validate_onboarding_details raised unless both are set; narrow the types for mypy.
    if program_id is None or admission_year is None:
        raise InvalidOnboardingError(INVALID_PROGRAM_MESSAGE)
    front_image = await process_id_card_async(front, "front")
    back_image = await process_id_card_async(back, "back")

    new_paths: list[str] = []
    try:
        for image in (front_image, back_image):
            path = await anyio.to_thread.run_sync(write_id_card, image.webp, storage_root)
            new_paths.append(path)
        locked = await users_repo.get_for_update(session, user_id)
        if locked is None:
            raise ApiError(401, ErrorCode.UNAUTHENTICATED, SESSION_ENDED_MESSAGE)
        _assert_can_upload(locked)
        assert_transition(locked.verification_status, VerificationStatus.PENDING)
        old_paths = [p for p in (locked.id_card_front_path, locked.id_card_back_path) if p]
        await users_repo.replace_id_card(
            session,
            locked,
            program_id=program_id,
            admission_year=admission_year,
            front_path=new_paths[0],
            back_path=new_paths[1],
            now=now_utc(),
        )
        await session.commit()
    except Exception:
        await session.rollback()
        for path in new_paths:
            await anyio.to_thread.run_sync(delete_id_card, path, storage_root)
        raise

    for path in old_paths:
        await anyio.to_thread.run_sync(delete_id_card, path, storage_root)
    logger.info(
        "ID card photos uploaded",
        extra={
            "user_id": str(user_id),
            "bytes_in": front_image.input_bytes + back_image.input_bytes,
            "bytes_out": len(front_image.webp) + len(back_image.webp),
            "duration_ms": round((time.monotonic() - started) * 1000),
        },
    )
    return locked


def _assert_can_upload(user: User) -> None:
    """``PENDING``, ``REVOKED`` and (effectively) ``EXPIRED`` may upload; ``APPROVED`` may not."""
    if effective_status(user) == VerificationStatus.APPROVED:
        raise InvalidOnboardingError(ALREADY_APPROVED_MESSAGE)
