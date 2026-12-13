"""Build the ``GET /me`` body, which ``POST /auth/google`` (#24) also returns on sign-in."""

from datetime import time

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.permissions import permissions_for
from app.core.time import to_ist
from app.models.enums import RejectionCode, VerificationStatus
from app.models.program import Program
from app.models.system_settings import SystemSettings
from app.models.user import User
from app.schemas.me import MeProgram, MeRejection, MeResponse, MeSettings
from app.services.verification import effective_status, rejection_message

__all__ = ["build_me_response", "build_me_settings"]


def _hhmm(value: time) -> str:
    return value.strftime("%H:%M")


def build_me_settings(settings: SystemSettings) -> MeSettings:
    """The ``settings`` object of ``GET /me``, from the row loaded for this request."""
    return MeSettings(
        opening_time=_hhmm(settings.opening_time),
        closing_time=_hhmm(settings.closing_time),
        slot_duration_mins=settings.slot_duration_mins,
        block_granularity_mins=settings.block_granularity_mins,
        max_block_series_days=settings.max_block_series_days,
        quota_scope=settings.quota_scope,
        max_courts_per_day=settings.max_courts_per_day,
        enable_self_cancellation=settings.enable_self_cancellation,
        self_cancel_cutoff_mins=settings.self_cancel_cutoff_mins,
        advance_booking_days=settings.advance_booking_days,
        no_show_after_mins=settings.no_show_after_mins,
        default_daily_quota=settings.default_daily_quota,
        walk_in_cutoff_mins=settings.walk_in_cutoff_mins,
        verification_validity_months=settings.verification_validity_months,
    )


async def _program(user: User, session: AsyncSession) -> MeProgram | None:
    """The user's programme, active or not (a deactivated one still describes the student)."""
    if user.program_id is None:
        return None
    # session.get, not user.program: a lazy load is not allowed on an async session.
    # populate_existing re-reads a row the session already holds, like the user and settings.
    # Moves to app/repositories/programs.py once #21 lands.
    program = await session.get(Program, user.program_id, populate_existing=True)
    if program is None:
        return None
    return MeProgram(id=program.id, name=program.name)


def _rejection(user: User, status: VerificationStatus) -> MeRejection | None:
    """The rejection the student sees, only while ``REVOKED`` (a re-upload clears it)."""
    if not user.is_student or status != VerificationStatus.REVOKED:
        return None
    return MeRejection(
        reason_code=user.rejection_code or RejectionCode.OTHER,
        message=rejection_message(user),
        rejected_at=to_ist(user.rejected_at) if user.rejected_at else None,
    )


async def build_me_response(
    user: User, settings: SystemSettings, session: AsyncSession
) -> MeResponse:
    """The signed-in user's own profile, routing state, permissions and settings.

    ``user`` and ``settings`` must be the rows loaded for this request (``get_current_user``,
    ``get_settings``), so a role, status or settings change shows on the next call. Staff always
    get ``verified_until = null``, ``onboarding_complete = true`` and no student fields
    (``id_card_uploaded_at``, ``rejection``); students get ``permissions = []`` and the effective
    ``verification_status`` (``effective_status``, so a lapsed approval reads ``EXPIRED``).
    Reads only; never commits.
    """
    staff = user.is_staff
    status = effective_status(user)
    uploaded_at = None if staff or user.id_card_uploaded_at is None else user.id_card_uploaded_at
    if uploaded_at is not None:
        uploaded_at = to_ist(uploaded_at)
    return MeResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        verification_status=status,
        verified_until=None if staff else user.verified_until,
        program=await _program(user, session),
        admission_year=user.admission_year,
        onboarding_complete=user.onboarding_complete,
        id_card_uploaded_at=uploaded_at,
        rejection=_rejection(user, status),
        permissions=sorted(permissions_for(user, settings)) if staff else [],
        settings=build_me_settings(settings),
    )
