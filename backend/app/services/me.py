"""Build the ``GET /me`` body, which ``POST /auth/google`` (#24) also returns on sign-in."""

from datetime import time

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.permissions import permissions_for
from app.models.program import Program
from app.models.system_settings import SystemSettings
from app.models.user import User
from app.schemas.me import MeProgram, MeResponse, MeSettings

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
        quota_scope=settings.quota_scope,
        max_courts_per_day=settings.max_courts_per_day,
        enable_self_cancellation=settings.enable_self_cancellation,
        self_cancel_cutoff_mins=settings.self_cancel_cutoff_mins,
        advance_booking_days=settings.advance_booking_days,
        no_show_after_mins=settings.no_show_after_mins,
        default_daily_quota=settings.default_daily_quota,
        walk_in_cutoff_mins=settings.walk_in_cutoff_mins,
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
    return MeProgram(id=program.id, name=program.name, duration_years=program.duration_years)


async def build_me_response(
    user: User, settings: SystemSettings, session: AsyncSession
) -> MeResponse:
    """The signed-in user's own profile, routing state, permissions and settings.

    ``user`` and ``settings`` must be the rows loaded for this request (``get_current_user``,
    ``get_settings``), so a role, status or settings change shows on the next call. Staff always
    get ``verified_until = null`` and ``onboarding_complete = true``; students get
    ``permissions = []``. Reads only; never commits.
    """
    staff = user.is_staff
    return MeResponse(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        verification_status=user.verification_status,
        verified_until=None if staff else user.verified_until,
        program=await _program(user, session),
        admission_year=user.admission_year,
        onboarding_complete=user.onboarding_complete,
        permissions=sorted(permissions_for(user, settings)) if staff else [],
        settings=build_me_settings(settings),
    )
