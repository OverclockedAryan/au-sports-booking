"""Model factories for database tests: valid rows with sensible defaults, all through the ORM.

Each factory takes the session first (like a repository), adds one row, flushes it and returns the
ORM object. Keyword arguments override any column, and the defaults pass every CHECK in the
migrations, so a test spells out only what it is about::

    student = await make_student(db_session)  # APPROVED, onboarded, both ID photos
    court = await make_venue(db_session, capacity=4)  # on a new sport
    first = await make_booking(db_session, student, court, start)  # spot 1

Factories flush but never commit: with ``db_session`` everything is rolled back after the test;
with ``committed_db`` the caller commits. Names and emails carry a counter and a random suffix, so
rows created by parallel sessions never collide on a unique constraint.

A rollback (for example after an expected ``IntegrityError``) expires every object the session
holds; re-read rows before passing them to another factory.
"""

import itertools
import uuid
from datetime import date, datetime, timedelta
from enum import Enum
from typing import Any, Final, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings_defaults import SETTINGS_DEFAULTS, settings_defaults
from app.core.time import now_utc, to_ist, today_ist
from app.models import AdminBlock, Booking, Program, Sport, SystemSettings, User, Venue
from app.models.enums import STAFF_ROLES, BookingStatus, Role, VerificationStatus
from app.models.system_settings import SETTINGS_ID
from app.repositories.bookings import lowest_free_spot, taken_spot_numbers
from app.storage.id_cards import new_relative_path

# An approved student's default verified_until, counted from today (IST).
DEFAULT_VALIDITY = timedelta(days=180)
# A booking's default length when no end is given (the default slot_duration_mins).
DEFAULT_SLOT_LENGTH = timedelta(minutes=60)
DEFAULT_BLOCK_REASON = "Practice"
DEFAULT_ADMIN_CANCEL_REASON = "Cancelled by staff"

_counter = itertools.count(1)


class _Unset(Enum):
    UNSET = "UNSET"


UNSET: Final = _Unset.UNSET
"""Default for parameters where ``None`` is a real value to store (``NULL``), not "use default"."""
type Unset = Literal[_Unset.UNSET]


def _unique() -> str:
    """``"<n>-<6 hex>"``: unique within the run and across parallel sessions."""
    return f"{next(_counter)}-{uuid.uuid4().hex[:6]}"


async def _save[RowT](session: AsyncSession, row: RowT) -> RowT:
    session.add(row)
    await session.flush()
    return row


async def make_program(
    session: AsyncSession,
    *,
    name: str | None = None,
    duration_years: int = 4,
    is_active: bool = True,
    **fields: Any,
) -> Program:
    """An active programme (4 years by default) with a unique name."""
    values: dict[str, Any] = {
        "name": name or f"Programme {_unique()}",
        "duration_years": duration_years,
        "is_active": is_active,
    }
    values.update(fields)
    return await _save(session, Program(**values))


async def make_sport(
    session: AsyncSession,
    *,
    name: str | None = None,
    is_active: bool = True,
    **fields: Any,
) -> Sport:
    """An active sport with a unique name and no per-sport overrides."""
    values: dict[str, Any] = {"name": name or f"Sport {_unique()}", "is_active": is_active}
    values.update(fields)
    return await _save(session, Sport(**values))


async def make_venue(
    session: AsyncSession,
    sport: Sport | None = None,
    *,
    capacity: int = 4,
    name: str | None = None,
    is_active: bool = True,
    **fields: Any,
) -> Venue:
    """An open court with ``capacity`` spots (4 by default) on ``sport``, or on a new sport."""
    if sport is None:
        sport = await make_sport(session)
    values: dict[str, Any] = {
        "sport_id": sport.id,
        "name": name or f"Court {_unique()}",
        "capacity": capacity,
        "is_active": is_active,
    }
    values.update(fields)
    return await _save(session, Venue(**values))


def _default_verified_until(status: VerificationStatus) -> date | None:
    if status is VerificationStatus.APPROVED:
        return today_ist() + DEFAULT_VALIDITY
    if status is VerificationStatus.EXPIRED:
        return today_ist() - timedelta(days=1)
    return None


async def make_student(
    session: AsyncSession,
    *,
    status: VerificationStatus = VerificationStatus.APPROVED,
    verified_until: date | Unset | None = UNSET,
    with_id_card: bool = True,
    program: Program | Unset | None = UNSET,
    admission_year: int | Unset | None = UNSET,
    **fields: Any,
) -> User:
    """A signed-in student; by default ``APPROVED`` and able to book.

    ``verified_until`` defaults by status: 180 days from today for ``APPROVED``, yesterday for
    ``EXPIRED``, otherwise ``NULL``. With ``with_id_card`` (the default) onboarding is complete:
    a new programme, an admission year, recorded consent and both ID photo paths (random, in the
    stored format; no files are written). Without it the student has no programme, admission year
    or photos, like a student who has just signed in. An explicit ``None`` for
    ``verified_until``, ``program`` or ``admission_year`` stores ``NULL`` (so an ``APPROVED``
    student with ``verified_until=None`` fails ``ck_users_approved_student_has_expiry``).
    """
    if verified_until is UNSET:
        verified_until = _default_verified_until(status)
    if program is UNSET:
        program = await make_program(session) if with_id_card else None
    if admission_year is UNSET:
        admission_year = today_ist().year - 1 if with_id_card else None
    n = _unique()
    values: dict[str, Any] = {
        "email": f"student.{n}@ahduni.edu.in",
        "full_name": f"Test Student {n}",
        "role": Role.STUDENT,
        "verification_status": status,
        "verified_until": verified_until,
        "program_id": program.id if program is not None else None,
        "admission_year": admission_year,
        "last_sign_in_at": now_utc(),
    }
    if with_id_card:
        uploaded_at = now_utc()
        values.update(
            id_card_front_path=new_relative_path(),
            id_card_back_path=new_relative_path(),
            id_card_uploaded_at=uploaded_at,
            id_card_consent_at=uploaded_at,
        )
    values.update(fields)
    return await _save(session, User(**values))


async def make_staff(
    session: AsyncSession,
    *,
    role: Role = Role.SUPER_ADMIN,
    signed_in: bool = True,
    **fields: Any,
) -> User:
    """A staff member: ``APPROVED`` with no ``verified_until``, as staff rows always are.

    ``signed_in=False`` gives a row pre-created on Staff & roles that has never been used: no
    ``full_name`` and no ``last_sign_in_at``.
    """
    if role not in STAFF_ROLES:
        raise ValueError(f"make_staff needs a staff role, not {role!r}; use make_student.")
    n = _unique()
    values: dict[str, Any] = {
        "email": f"staff.{n}@ahduni.edu.in",
        "full_name": f"Test Staff {n}" if signed_in else None,
        "role": role,
        "verification_status": VerificationStatus.APPROVED,
        "last_sign_in_at": now_utc() if signed_in else None,
    }
    values.update(fields)
    return await _save(session, User(**values))


async def make_booking(
    session: AsyncSession,
    user: User,
    venue: Venue,
    start: datetime,
    *,
    end: datetime | None = None,
    status: BookingStatus = BookingStatus.CONFIRMED,
    spot_no: int | None = None,
    **fields: Any,
) -> Booking:
    """A booking of ``user`` on ``venue`` for ``[start, end)`` (one hour by default).

    ``booking_date`` is the IST date of ``start`` and ``sport_id`` is the court's sport. Unless
    ``spot_no`` is given it is the lowest spot in ``1..capacity`` not held by a ``CONFIRMED``
    booking overlapping the slot, so consecutive calls for one slot get 1, 2, 3, ...; a
    ``CONFIRMED`` booking on a full slot raises ``ValueError`` (pass ``spot_no`` to overfill on
    purpose). A ``NO_SHOW`` gets ``no_show_at`` and a ``CANCELLED_BY_ADMIN`` gets a reason, as
    the CHECKs require. No business rule (quota, verification, blocks) is checked.
    """
    end = end or start + DEFAULT_SLOT_LENGTH
    booking_date = to_ist(start).date()  # also rejects a naive start
    if spot_no is None:
        taken = await taken_spot_numbers(session, venue.id, start, end)
        spot_no = lowest_free_spot(taken, venue.capacity)
        if spot_no is None:
            if status is BookingStatus.CONFIRMED:
                raise ValueError(
                    "Every spot on this court is taken for that slot; pass spot_no to overfill."
                )
            spot_no = 1  # rows that are not CONFIRMED hold no spot
    values: dict[str, Any] = {
        "user_id": user.id,
        "venue_id": venue.id,
        "sport_id": venue.sport_id,
        "booking_date": booking_date,
        "start_time": start,
        "end_time": end,
        "spot_no": spot_no,
        "status": status,
    }
    if status is BookingStatus.NO_SHOW:
        values["no_show_at"] = now_utc()
    if status is BookingStatus.CANCELLED_BY_ADMIN:
        values["cancellation_reason"] = DEFAULT_ADMIN_CANCEL_REASON
    values.update(fields)
    return await _save(session, Booking(**values))


async def make_block(
    session: AsyncSession,
    venue: Venue,
    start: datetime,
    end: datetime,
    *,
    reason: str = DEFAULT_BLOCK_REASON,
    created_by: User | None = None,
    **fields: Any,
) -> AdminBlock:
    """A one-off block on ``venue`` for ``[start, end)``, dated by ``start`` in IST.

    ``created_by`` defaults to a new Super admin. Pass ``recurrence_group_id`` to put rows in one
    series.
    """
    if created_by is None:
        created_by = await make_staff(session, role=Role.SUPER_ADMIN)
    values: dict[str, Any] = {
        "venue_id": venue.id,
        "block_date": to_ist(start).date(),
        "start_time": start,
        "end_time": end,
        "reason": reason,
        "created_by": created_by.id,
    }
    values.update(fields)
    return await _save(session, AdminBlock(**values))


async def make_settings(session: AsyncSession, **overrides: Any) -> SystemSettings:
    """Make the ``system_settings`` singleton hold the documented defaults plus ``overrides``.

    Creates the row if it is missing, otherwise resets every setting on it, so the result never
    depends on an earlier call. ``updated_by`` may be passed too; any other unknown name raises
    ``TypeError``.
    """
    unknown = set(overrides) - set(SETTINGS_DEFAULTS) - {"updated_by"}
    if unknown:
        raise TypeError(f"Not system_settings columns: {', '.join(sorted(unknown))}")
    values = settings_defaults() | overrides
    settings = await session.get(SystemSettings, SETTINGS_ID, populate_existing=True)
    if settings is None:
        return await _save(session, SystemSettings(id=SETTINGS_ID, **values))
    for key, value in values.items():
        setattr(settings, key, value)
    await session.flush()
    return settings
