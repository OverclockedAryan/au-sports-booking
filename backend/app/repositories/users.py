"""Queries on ``users``: reads, locks and writes only, no business rules, no commits.

Onboarding uses ``get_for_update`` and ``replace_id_card``. Sign-in and staff bootstrap use
``insert_user_if_absent``, ``get_user_by_email``, ``super_admin_exists`` and ``add_staff_user``.
Staff & roles (#68) uses ``list_staff``, ``get_user_by_id``, ``get_staff_by_id_for_no_key_update``,
``lock_super_admins_for_no_key_update``, ``count_signed_in_super_admins`` and
``has_user_references``.
The staff Home (#62) uses ``pending_queue`` and ``count_access_ending``.
The ID checks pages use the student queries below (bulk approval locks its batch with
``lock_students_for_no_key_update``): they only ever return ``role = 'student'``
rows (staff live on Staff & roles), and their status filters use the *effective* status of
``app.services.verification.effective_status`` in SQL: an ``APPROVED`` student whose
``verified_until`` is before ``today`` counts as ``EXPIRED``.
"""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Any, Final

from sqlalchemy import ColumnElement, and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.admin_block import AdminBlock
from app.models.audit_log import AuditLog
from app.models.booking import Booking
from app.models.enums import Role, VerificationStatus
from app.models.system_settings import SystemSettings
from app.models.user import User, normalize_email

__all__ = [
    "LIKE_ESCAPE",
    "PendingQueue",
    "StudentListStatus",
    "StudentPage",
    "add_staff_user",
    "count_access_ending",
    "count_signed_in_super_admins",
    "escape_like",
    "get_for_update",
    "get_staff_by_id_for_no_key_update",
    "get_student",
    "get_student_for_no_key_update",
    "get_user_by_email",
    "get_user_by_id",
    "has_user_references",
    "insert_user_if_absent",
    "list_staff",
    "list_students",
    "lock_students_for_no_key_update",
    "lock_super_admins_for_no_key_update",
    "pending_queue",
    "replace_id_card",
    "super_admin_exists",
]


async def insert_user_if_absent(
    session: AsyncSession,
    *,
    email: str,
    full_name: str | None,
    role: Role,
    verification_status: VerificationStatus,
    last_sign_in_at: datetime | None,
) -> uuid.UUID | None:
    """``INSERT ... ON CONFLICT (email) DO NOTHING``; return the new id, or ``None`` if it exists.

    ``email`` is stored stripped and lowercase (``normalize_email``): this Core insert skips the
    model's ``@validates``. A concurrent insert of the same email waits for the other transaction
    and then does nothing. Invitations pass a null name and sign-in time. Avoiding a unique
    violation also keeps the conflicting email out of PostgreSQL's error log.
    """
    statement = (
        pg_insert(User)
        .values(
            email=normalize_email(email),
            full_name=full_name,
            role=role,
            verification_status=verification_status,
            last_sign_in_at=last_sign_in_at,
        )
        .on_conflict_do_nothing(index_elements=[User.email])
        .returning(User.id)
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def get_user_by_email(
    session: AsyncSession, email: str, *, for_no_key_update: bool = False
) -> User | None:
    """Load the user with this email (compared after ``normalize_email``), or ``None``.

    ``populate_existing`` refreshes an instance this session already holds. With
    ``for_no_key_update=True`` the row is locked ``FOR NO KEY UPDATE`` until the transaction ends
    (the global lock order starts with ``users`` in this mode; booking-engine.md).
    """
    statement = (
        select(User)
        .where(User.email == normalize_email(email))
        .execution_options(populate_existing=True)
    )
    if for_no_key_update:
        statement = statement.with_for_update(key_share=True)
    return (await session.execute(statement)).scalar_one_or_none()


async def get_user_by_id(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    """Re-read the user row by primary key (no lock), or ``None``."""
    statement = select(User).where(User.id == user_id).execution_options(populate_existing=True)
    return (await session.execute(statement)).scalar_one_or_none()


async def super_admin_exists(session: AsyncSession) -> bool:
    """True when at least one ``super_admin`` row exists."""
    statement = select(select(User.id).where(User.role == Role.SUPER_ADMIN).exists())
    return bool((await session.execute(statement)).scalar_one())


async def add_staff_user(session: AsyncSession, *, email: str, role: Role) -> User:
    """Insert a pre-created staff row (no name, never signed in) and flush it.

    The row is ``APPROVED`` with no ``verified_until``, as ``ck_users_staff_always_approved``
    requires. Raises ``IntegrityError`` if the email already exists; callers look it up first.
    """
    user = User(
        email=email,
        role=role,
        verification_status=VerificationStatus.APPROVED,
        verified_until=None,
    )
    session.add(user)
    await session.flush()
    return user


def _staff_role_order() -> ColumnElement[int]:
    return case(
        (User.role == Role.SUPER_ADMIN, 0),
        (User.role == Role.RECEPTION_ADMIN, 1),
        (User.role == Role.VIEW_ONLY, 2),
        else_=3,
    )


async def list_staff(session: AsyncSession) -> list[User]:
    """All staff rows (``role <> 'student'``), ordered SA -> RA -> VO, then name/email."""
    stmt = (
        select(User)
        .where(User.role != Role.STUDENT)
        .order_by(
            _staff_role_order(),
            func.lower(User.full_name).asc().nulls_last(),
            User.email.asc(),
            User.id.asc(),
        )
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(stmt)).all())


async def get_staff_by_id_for_no_key_update(
    session: AsyncSession, user_id: uuid.UUID
) -> User | None:
    """Lock and re-read one staff row ``FOR NO KEY UPDATE``; ``None`` for students/unknown ids."""
    stmt = (
        select(User)
        .where(User.id == user_id, User.role != Role.STUDENT)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_super_admins_for_no_key_update(session: AsyncSession) -> list[User]:
    """Lock every ``super_admin`` row ``ORDER BY id FOR NO KEY UPDATE`` and return them.

    Never ``FOR UPDATE`` on ``users`` (booking-engine.md §2): foreign-key checks take
    ``FOR KEY SHARE`` on the referenced user row and would wait on ``FOR UPDATE``.
    """
    stmt = (
        select(User)
        .where(User.role == Role.SUPER_ADMIN)
        .order_by(User.id.asc())
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(stmt)).all())


async def count_signed_in_super_admins(session: AsyncSession) -> int:
    """Count ``super_admin`` rows that have signed in at least once."""
    stmt = (
        select(func.count())
        .select_from(User)
        .where(User.role == Role.SUPER_ADMIN, User.last_sign_in_at.is_not(None))
    )
    return (await session.execute(stmt)).scalar_one()


async def has_user_references(session: AsyncSession, user_id: uuid.UUID) -> bool:
    """True when any foreign key in the database points to ``user_id``."""
    stmt = select(
        or_(
            select(AuditLog.id).where(AuditLog.actor_id == user_id).exists(),
            select(AdminBlock.id).where(AdminBlock.created_by == user_id).exists(),
            select(Booking.id).where(Booking.user_id == user_id).exists(),
            select(Booking.id).where(Booking.no_show_by == user_id).exists(),
            select(User.id).where(User.approved_by == user_id).exists(),
            select(User.id).where(User.rejected_by == user_id).exists(),
            select(SystemSettings.id).where(SystemSettings.updated_by == user_id).exists(),
        )
    )
    return bool((await session.execute(stmt)).scalar_one())


LIKE_ESCAPE: Final = "\\"


class StudentListStatus(StrEnum):
    """The ``status`` filter of ``GET /admin/users``."""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REVOKED = "REVOKED"
    EXPIRED = "EXPIRED"
    ALL = "ALL"


@dataclass(frozen=True, slots=True)
class StudentPage:
    """One page of students and the total number matching the filters."""

    students: list[User]
    total: int


@dataclass(frozen=True, slots=True)
class PendingQueue:
    """The ID check waiting queue: how many students wait and since when the oldest does."""

    waiting_count: int
    oldest_waiting_since: datetime | None


def escape_like(term: str) -> str:
    """``term`` with ``\\``, ``%`` and ``_`` escaped, so ``LIKE ... ESCAPE '\\'`` matches it
    literally."""
    return (
        term.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", f"{LIKE_ESCAPE}%")
        .replace("_", f"{LIKE_ESCAPE}_")
    )


def _is_student() -> ColumnElement[bool]:
    return User.role == Role.STUDENT


def _onboarded() -> ColumnElement[bool]:
    """SQL twin of ``User.onboarding_complete`` for a student."""
    return and_(
        User.program_id.is_not(None),
        User.admission_year.is_not(None),
        User.id_card_consent_at.is_not(None),
        User.id_card_front_path.is_not(None),
        User.id_card_back_path.is_not(None),
    )


def _pending() -> ColumnElement[bool]:
    """In the waiting queue: ``PENDING`` and onboarding complete."""
    return and_(_is_student(), User.verification_status == VerificationStatus.PENDING, _onboarded())


def _effectively_approved(today: date) -> ColumnElement[bool]:
    return and_(
        User.verification_status == VerificationStatus.APPROVED,
        User.verified_until.is_not(None),
        User.verified_until >= today,
    )


def _effectively_expired(today: date) -> ColumnElement[bool]:
    return or_(
        User.verification_status == VerificationStatus.EXPIRED,
        and_(
            User.verification_status == VerificationStatus.APPROVED,
            User.verified_until.is_not(None),
            User.verified_until < today,
        ),
    )


def _status_condition(status: StudentListStatus, today: date) -> ColumnElement[bool]:
    match status:
        case StudentListStatus.PENDING:
            return _pending()
        case StudentListStatus.APPROVED:
            return _effectively_approved(today)
        case StudentListStatus.EXPIRED:
            return _effectively_expired(today)
        case StudentListStatus.REVOKED:
            return User.verification_status == VerificationStatus.REVOKED
        case StudentListStatus.ALL:
            return _is_student()


def _order_by(status: StudentListStatus) -> list[Any]:
    match status:
        case StudentListStatus.PENDING:
            order: list[Any] = [User.id_card_uploaded_at.asc().nulls_last()]
        case StudentListStatus.APPROVED | StudentListStatus.EXPIRED:
            order = [User.verified_until.asc().nulls_last()]
        case StudentListStatus.REVOKED:
            order = [User.rejected_at.desc().nulls_last()]
        case StudentListStatus.ALL:
            order = [User.full_name.asc().nulls_last()]
    return [*order, User.id]


async def list_students(
    session: AsyncSession,
    *,
    status: StudentListStatus,
    today: date,
    expiring_within_days: int | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> StudentPage:
    """Students matching the filters, in the order of ``status``, one page at a time.

    ``today`` is today in IST. ``expiring_within_days`` keeps students whose ``verified_until`` is
    between ``today`` and ``today + N`` (inclusive) and applies to ``APPROVED`` only (the service
    refuses it for other statuses). ``q`` is a case-insensitive substring of the name or email,
    matched literally (``%`` and ``_`` are escaped); a bound parameter, never part of the SQL text.
    Programme, approver and rejecter are loaded with the rows. The caller bounds ``page_size``.
    """
    conditions = [_status_condition(status, today)]
    if expiring_within_days is not None:
        conditions.append(User.verified_until >= today)
        conditions.append(User.verified_until <= today + timedelta(days=expiring_within_days))
    if q:
        pattern = f"%{escape_like(q)}%"
        conditions.append(
            or_(
                User.full_name.ilike(pattern, escape=LIKE_ESCAPE),
                User.email.ilike(pattern, escape=LIKE_ESCAPE),
            )
        )
    total = (
        await session.execute(select(func.count()).select_from(User).where(*conditions))
    ).scalar_one()
    stmt = (
        select(User)
        .where(*conditions)
        .options(
            selectinload(User.program),
            selectinload(User.approver),
            selectinload(User.rejecter),
        )
        .order_by(*_order_by(status))
        .offset((page - 1) * page_size)
        .limit(page_size)
        .execution_options(populate_existing=True)
    )
    return StudentPage(students=list((await session.scalars(stmt)).all()), total=total)


async def get_student(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    """The student with ``user_id`` (programme, approver and rejecter loaded), else ``None``.

    ``None`` for staff and unknown ids alike. Re-reads the row even if the session holds it.
    """
    stmt = (
        select(User)
        .where(User.id == user_id, _is_student())
        .options(
            selectinload(User.program),
            selectinload(User.approver),
            selectinload(User.rejecter),
        )
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_student_for_no_key_update(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    """Like ``get_student``, but locks the row ``FOR NO KEY UPDATE`` until the transaction ends.

    The first lock of every verification change (booking-engine.md §3 "Lock order": ``users``
    comes first); never ``FOR UPDATE``, which would block the foreign-key checks of audit rows.
    The row is re-read under the lock, so the status seen is current.
    """
    stmt = (
        select(User)
        .where(User.id == user_id, _is_student())
        .options(
            selectinload(User.program),
            selectinload(User.approver),
            selectinload(User.rejecter),
        )
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_students_for_no_key_update(
    session: AsyncSession, user_ids: Collection[uuid.UUID]
) -> list[User]:
    """Lock the students among ``user_ids`` ``ORDER BY id FOR NO KEY UPDATE`` and return them.

    Bulk approval (#41) locks its whole batch with this one statement before changing anyone.
    Staff and unknown ids are simply not returned. The ascending ``id`` order is the one every
    multi-student lock uses (the expiry sweep too), so two overlapping batches, or a batch and a
    single approve or reject, wait on each other instead of deadlocking. Rows are re-read under
    the lock. No relationships are loaded.
    """
    if not user_ids:
        return []
    stmt = (
        select(User)
        .where(User.id.in_(user_ids), _is_student())
        .order_by(User.id.asc())
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(stmt)).all())


async def pending_queue(session: AsyncSession) -> PendingQueue:
    """Size of the ID check waiting queue and the upload time of its oldest entry."""
    stmt = select(func.count(), func.min(User.id_card_uploaded_at)).where(_pending())
    count, oldest = (await session.execute(stmt)).one()
    return PendingQueue(waiting_count=count, oldest_waiting_since=oldest)


async def count_access_ending(session: AsyncSession, *, first_day: date, last_day: date) -> int:
    """Students whose access ends soon: effectively ``APPROVED`` on ``first_day`` (today) with
    ``verified_until <= last_day`` (both ends inclusive). The same students as the ID checks
    list with ``status=APPROVED`` and ``expiring_within_days``; past ``verified_until`` they are
    ``EXPIRED`` and not counted."""
    stmt = (
        select(func.count())
        .select_from(User)
        .where(_is_student(), _effectively_approved(first_day), User.verified_until <= last_day)
    )
    return (await session.execute(stmt)).scalar_one()


async def get_for_update(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    """Lock and re-read one user ``FOR NO KEY UPDATE``, or ``None``.

    Never ``FOR UPDATE`` on ``users`` (booking-engine.md §2): foreign-key checks take
    ``FOR KEY SHARE`` on the referenced user row. ``populate_existing`` replaces any stale
    copy the session already holds with the locked row.
    """
    stmt = (
        select(User)
        .where(User.id == user_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return await session.scalar(stmt)


async def replace_id_card(
    session: AsyncSession,
    user: User,
    *,
    program_id: int,
    admission_year: int,
    front_path: str,
    back_path: str,
    now: datetime,
) -> None:
    """Store new onboarding details and photo paths and put the student in the ID queue.

    Sets ``PENDING`` and clears the last rejection; ``verified_until`` is left as it was. Flushes
    so a constraint violation surfaces here; the caller commits.
    """
    user.program_id = program_id
    user.admission_year = admission_year
    user.id_card_front_path = front_path
    user.id_card_back_path = back_path
    user.id_card_uploaded_at = now
    user.id_card_consent_at = now
    user.verification_status = VerificationStatus.PENDING
    user.rejection_code = None
    user.rejection_message = None
    user.rejected_at = None
    user.rejected_by = None
    await session.flush()
