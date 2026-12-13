"""ID checks: the student queue and one student's record (#38), approve (#39), reject (#40) and
bulk approve (#41).

``get_student_detail`` returns the item to send back after an action, and
``build_student_item`` turns a student row already held (after locking and changing it) into the
same response. ``approve_locked_student`` / ``reject_locked_student`` change one locked student
and never commit; ``approve_student``, ``reject_student`` and ``bulk_approve_students`` own the
transaction and commit once at the end.
"""

import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from types import MappingProxyType
from typing import Final

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError, ErrorCode
from app.core.time import now_utc, to_ist, today_ist
from app.db.errors import map_integrity_error
from app.models.enums import (
    AuditAction,
    AuditTarget,
    EmailTemplate,
    RejectionCode,
    VerificationStatus,
)
from app.models.system_settings import SystemSettings
from app.models.user import User
from app.repositories import users as users_repo
from app.repositories.email_outbox import enqueue_email
from app.repositories.system_settings import get_system_settings
from app.repositories.users import StudentListStatus
from app.schemas.admin_users import (
    AdminStudent,
    AdminStudentList,
    BulkApprovedStudent,
    BulkApproveResult,
    BulkApproveStudent,
    BulkSkippedStudent,
    BulkSkipReason,
    StaffRef,
    StudentRejection,
    VerifiedUntilSource,
)
from app.schemas.me import MeProgram
from app.services.audit import record_audit
from app.services.verification import (
    DEFAULT_REJECTION_MESSAGES,
    INVALID_STATUS_TRANSITION_MESSAGE,
    ResolvedVerifiedUntil,
    VerifiedUntilProposal,
    assert_transition,
    compute_verified_until,
    effective_status,
    rejection_message,
    resolve_verified_until,
)

__all__ = [
    "approve_locked_student",
    "approve_student",
    "build_student_item",
    "bulk_approve_students",
    "get_student_detail",
    "list_students",
    "reject_locked_student",
    "reject_student",
]

NOT_FOUND_MESSAGE = "We couldn't find that student."
EXPIRING_ONLY_WITH_APPROVED = "expiring_within_days can only be used with status=APPROVED."
SEARCH_TOO_SHORT = "Search needs at least 2 characters."
SEARCH_TOO_LONG = "Search can be at most 100 characters."
SEARCH_MAX_LENGTH = 100
SEARCH_BAD_CHARACTER = "Search can't contain that character."
PHOTOS_CHANGED_MESSAGE = (
    "This student has sent new photos since you opened them. Please look again."
)
REASON_REQUIRED_MESSAGE = "Write the message the student will see."
REUPLOAD_PATH = "/onboarding/photos"
ONBOARDING_INCOMPLETE_MESSAGE = "This student hasn't sent their details and photos yet."


def _staff_ref(user: User | None) -> StaffRef | None:
    return None if user is None else StaffRef(id=user.id, full_name=user.full_name)


def _photo_url(user: User, side: str, present: bool) -> str | None:
    return f"/api/v1/admin/users/{user.id}/id-card/{side}" if present else None


def build_student_item(student: User, today: date, proposal: VerifiedUntilProposal) -> AdminStudent:
    """The response item for ``student``, whose programme, approver and rejecter must be loaded.

    Uses the effective status on ``today`` (IST), so an approval past ``verified_until`` reads
    ``EXPIRED``. ``proposal`` (``compute_verified_until`` for ``today``) fills
    ``proposed_verified_until`` and its source, which are never null (ADR-012).
    """
    status = effective_status(student, today)
    program = student.program
    rejection = None
    if status == VerificationStatus.REVOKED:
        rejection = StudentRejection(
            reason_code=student.rejection_code or RejectionCode.OTHER,
            message=rejection_message(student),
            rejected_at=to_ist(student.rejected_at) if student.rejected_at else None,
            rejected_by=_staff_ref(student.rejecter),
        )
    has_front = student.id_card_front_path is not None
    has_back = student.id_card_back_path is not None
    return AdminStudent(
        id=student.id,
        email=student.email,
        full_name=student.full_name,
        program=None if program is None else MeProgram(id=program.id, name=program.name),
        admission_year=student.admission_year,
        verification_status=status,
        verified_until=student.verified_until,
        id_card_uploaded_at=(
            to_ist(student.id_card_uploaded_at) if student.id_card_uploaded_at else None
        ),
        has_front_photo=has_front,
        has_back_photo=has_back,
        front_photo_url=_photo_url(student, "front", has_front),
        back_photo_url=_photo_url(student, "back", has_back),
        approved_at=to_ist(student.approved_at) if student.approved_at else None,
        approved_by=_staff_ref(student.approver),
        rejection=rejection,
        proposed_verified_until=proposal.verified_until,
        proposed_verified_until_source=proposal.source,
    )


async def list_students(
    session: AsyncSession,
    *,
    status: StudentListStatus = StudentListStatus.PENDING,
    expiring_within_days: int | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> AdminStudentList:
    """One page of the ID checks list plus the waiting-queue header (api-design.md "ID Checks").

    ``expiring_within_days`` is only valid with ``APPROVED`` (``422 VALIDATION_ERROR`` otherwise);
    ``q`` is trimmed, needs 2-100 characters and may not contain a NUL byte (also ``422``).
    ``waiting_count`` and ``oldest_waiting_since`` describe the ``PENDING`` queue whatever the
    filter. The router bounds ``page`` and ``page_size``.
    """
    if expiring_within_days is not None and status != StudentListStatus.APPROVED:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, EXPIRING_ONLY_WITH_APPROVED)
    term = q.strip() if q is not None else None
    if term is not None and len(term) < 2:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, SEARCH_TOO_SHORT)
    if term is not None and len(term) > SEARCH_MAX_LENGTH:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, SEARCH_TOO_LONG)
    if term is not None and "\x00" in term:
        # PostgreSQL text cannot hold NUL; the query would fail with a 500.
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, SEARCH_BAD_CHARACTER)
    today = today_ist()
    proposal = compute_verified_until(await get_system_settings(session), today)
    result = await users_repo.list_students(
        session,
        status=status,
        today=today,
        expiring_within_days=expiring_within_days,
        q=term,
        page=page,
        page_size=page_size,
    )
    queue = await users_repo.pending_queue(session)
    return AdminStudentList(
        items=[build_student_item(student, today, proposal) for student in result.students],
        total=result.total,
        page=page,
        page_size=page_size,
        waiting_count=queue.waiting_count,
        oldest_waiting_since=(
            to_ist(queue.oldest_waiting_since) if queue.oldest_waiting_since else None
        ),
    )


async def get_student_detail(session: AsyncSession, user_id: uuid.UUID) -> AdminStudent:
    """One student's record; ``404 NOT_FOUND`` for staff and unknown ids."""
    student = await users_repo.get_student(session, user_id)
    if student is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, NOT_FOUND_MESSAGE)
    today = today_ist()
    proposal = compute_verified_until(await get_system_settings(session), today)
    return build_student_item(student, today, proposal)


async def approve_locked_student(
    session: AsyncSession,
    *,
    actor: User,
    student: User,
    settings: SystemSettings,
    today: date,
    requested_until: date | None = None,
    expected_uploaded_at: datetime | None = None,
    batch_id: uuid.UUID | None = None,
) -> ResolvedVerifiedUntil:
    """Approve ``student``, who must already be locked ``FOR NO KEY UPDATE`` (and re-read).

    Checks the transition (``409 INVALID_STATUS_TRANSITION``; already ``APPROVED`` is refused
    too, a lapsed approval counts as ``EXPIRED``), that the photos are still the ones the approver
    saw when ``expected_uploaded_at`` is given (``409 ID_PHOTOS_CHANGED``; compared as instants,
    so any UTC offset works), complete onboarding including both ID photos
    (``400 INVALID_ONBOARDING``) and any typed ``requested_until`` (from today to 10 years ahead,
    else ``400 VERIFICATION_EXPIRY_REQUIRED``). Without a typed date the student gets ``today`` +
    ``verification_validity_months`` (ADR-012), so there is always one. Then sets the approval
    columns, clears the rejection and the reminder stamp, and adds the ``ID_APPROVED`` audit row
    and the ``VERIFICATION_APPROVED`` email to ``session``, and returns the date stored and its
    source. Every check comes before the first write. Does not commit; the caller commits (or
    rolls everything back). Bulk approval (#41) calls it per student with the batch's
    ``batch_id`` (the audit row then also gets ``details.bulk = true`` and ``details.batch_id``)
    and lists a student refused with ``ID_PHOTOS_CHANGED`` or ``INVALID_ONBOARDING`` as skipped,
    so one student never blocks the rest of the batch.
    """
    current = effective_status(student, today)
    if current == VerificationStatus.APPROVED:
        raise ApiError(409, ErrorCode.INVALID_STATUS_TRANSITION, INVALID_STATUS_TRANSITION_MESSAGE)
    assert_transition(current, VerificationStatus.APPROVED)
    if expected_uploaded_at is not None and student.id_card_uploaded_at != expected_uploaded_at:
        raise ApiError(409, ErrorCode.ID_PHOTOS_CHANGED, PHOTOS_CHANGED_MESSAGE)
    if not student.onboarding_complete:
        raise ApiError(400, ErrorCode.INVALID_ONBOARDING, ONBOARDING_INCOMPLETE_MESSAGE)
    resolved = resolve_verified_until(
        requested_until, compute_verified_until(settings, today), today
    )
    before = {"verification_status": current, "verified_until": student.verified_until}
    student.verification_status = VerificationStatus.APPROVED
    student.verified_until = resolved.verified_until
    student.approved_by = actor.id
    student.approved_at = now_utc()
    student.rejection_code = None
    student.rejection_message = None
    student.rejected_at = None
    student.rejected_by = None
    student.expiry_reminder_sent_at = None
    await session.flush()
    await record_audit(
        session,
        actor=actor,
        action=AuditAction.ID_APPROVED,
        target_type=AuditTarget.USER,
        target_id=student.id,
        before=before,
        after={
            "verification_status": VerificationStatus.APPROVED,
            "verified_until": resolved.verified_until,
        },
        extra=(
            {"source": resolved.source}
            if batch_id is None
            else {"source": resolved.source, "bulk": True, "batch_id": batch_id}
        ),
    )
    await enqueue_email(
        session,
        to_email=student.email,
        template=EmailTemplate.VERIFICATION_APPROVED,
        payload={"full_name": student.full_name, "verified_until": resolved.verified_until},
    )
    return resolved


async def approve_student(
    session: AsyncSession,
    *,
    actor: User,
    user_id: uuid.UUID,
    verified_until: date | None = None,
    expected_status: VerificationStatus | None = None,
    expected_id_card_uploaded_at: datetime | None = None,
) -> AdminStudent:
    """Approve one student in one transaction and return the updated item (#39).

    Locks the student ``FOR NO KEY UPDATE`` (``404 NOT_FOUND`` for staff and unknown ids), refuses
    a stale ``expected_status`` (compared with the effective status) with
    ``409 INVALID_STATUS_TRANSITION``, then ``approve_locked_student``. Commits at the end; any
    error rolls the status change, audit row and email back together.
    """
    student = await users_repo.get_student_for_no_key_update(session, user_id)
    if student is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, NOT_FOUND_MESSAGE)
    today = today_ist()
    if expected_status is not None and expected_status != effective_status(student, today):
        raise ApiError(409, ErrorCode.INVALID_STATUS_TRANSITION, INVALID_STATUS_TRANSITION_MESSAGE)
    settings = await get_system_settings(session)
    await approve_locked_student(
        session,
        actor=actor,
        student=student,
        settings=settings,
        today=today,
        requested_until=verified_until,
        expected_uploaded_at=expected_id_card_uploaded_at,
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        if (mapped := map_integrity_error(exc)) is None:
            raise
        raise mapped from exc
    return await get_student_detail(session, user_id)


_BULK_SKIP_REASONS: Final[Mapping[ErrorCode, BulkSkipReason]] = MappingProxyType(
    {
        ErrorCode.ID_PHOTOS_CHANGED: BulkSkipReason.PHOTOS_CHANGED,
        ErrorCode.INVALID_ONBOARDING: BulkSkipReason.INCOMPLETE,
    }
)
"""``approve_locked_student`` refusals that skip one student of a batch instead of failing it."""


async def bulk_approve_students(
    session: AsyncSession,
    *,
    actor: User,
    students: Sequence[BulkApproveStudent],
    verified_until: date | None = None,
) -> BulkApproveResult:
    """Approve several waiting students in one transaction ("Approve several at once", #41).

    A typed ``verified_until`` (shared by everyone) is checked first: outside today..today + 10
    years the whole request is ``400 VERIFICATION_EXPIRY_REQUIRED`` and nothing changes. Then
    every named student is locked at once, ``ORDER BY id FOR NO KEY UPDATE``, and each is decided
    on their own, in request order: staff and unknown ids are skipped as ``NOT_FOUND``, anyone not
    ``PENDING`` (someone else acted, or a resend of the same batch) as ``NOT_PENDING``; the rest go
    through ``approve_locked_student`` exactly like a single approval, which skips a student with
    new photos as ``PHOTOS_CHANGED`` and one with missing details or photos as ``INCOMPLETE``.
    Each approved student gets their own ``ID_APPROVED`` audit row (``details.bulk = true`` and one
    ``details.batch_id`` for the whole request) and their own ``VERIFICATION_APPROVED`` email,
    which is only queued: the worker throttles sending. Commits once at the end.
    """
    today = today_ist()
    settings = await get_system_settings(session)
    if verified_until is not None:
        # The shared date applies to everyone: refuse a bad one before anyone is locked.
        resolve_verified_until(verified_until, compute_verified_until(settings, today), today)
    locked = await users_repo.lock_students_for_no_key_update(
        session, [entry.user_id for entry in students]
    )
    by_id = {student.id: student for student in locked}
    batch_id = uuid.uuid4()
    approved: list[BulkApprovedStudent] = []
    skipped: list[BulkSkippedStudent] = []
    for entry in students:
        student = by_id.get(entry.user_id)
        if student is None:
            skipped.append(BulkSkippedStudent(id=entry.user_id, reason=BulkSkipReason.NOT_FOUND))
            continue
        if effective_status(student, today) != VerificationStatus.PENDING:
            skipped.append(BulkSkippedStudent(id=student.id, reason=BulkSkipReason.NOT_PENDING))
            continue
        try:
            resolved = await approve_locked_student(
                session,
                actor=actor,
                student=student,
                settings=settings,
                today=today,
                requested_until=verified_until,
                expected_uploaded_at=entry.expected_id_card_uploaded_at,
                batch_id=batch_id,
            )
        except ApiError as exc:
            reason = _BULK_SKIP_REASONS.get(exc.error_code)
            if reason is None:
                raise
            skipped.append(BulkSkippedStudent(id=student.id, reason=reason))
            continue
        approved.append(
            BulkApprovedStudent(
                id=student.id,
                full_name=student.full_name,
                verified_until=resolved.verified_until,
                source=VerifiedUntilSource(resolved.source),
            )
        )
    try:
        await session.commit()
    except IntegrityError as exc:
        if (mapped := map_integrity_error(exc)) is None:
            raise
        raise mapped from exc
    return BulkApproveResult(approved=approved, skipped=skipped, approved_count=len(approved))


async def reject_locked_student(
    session: AsyncSession,
    *,
    actor: User,
    student: User,
    today: date,
    reason_code: RejectionCode | None,
    reason: str | None,
) -> None:
    """Reject ``student``, who must already be locked ``FOR NO KEY UPDATE`` (and re-read).

    Only a ``PENDING`` student can be rejected here (``409 INVALID_STATUS_TRANSITION`` otherwise;
    revoking an approved or expired student is #42), and only once they have sent their details and
    both photos (``400 INVALID_ONBOARDING``, as approve). The stored message is ``reason`` (already
    trimmed by the request schema) or, when staff gave none, the default for ``reason_code``;
    ``OTHER`` always needs ``reason``. All checks come before any write. Sets the status and the
    rejection columns (photos are kept) and adds the ``ID_REJECTED`` audit row and the
    ``VERIFICATION_REVOKED`` email to ``session``. Does not commit.
    """
    code = reason_code or RejectionCode.OTHER
    message = reason if reason is not None else DEFAULT_REJECTION_MESSAGES[code]
    if reason is None and code == RejectionCode.OTHER:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, REASON_REQUIRED_MESSAGE)
    current = effective_status(student, today)
    assert_transition(current, VerificationStatus.REVOKED)
    if current != VerificationStatus.PENDING:
        raise ApiError(409, ErrorCode.INVALID_STATUS_TRANSITION, INVALID_STATUS_TRANSITION_MESSAGE)
    if not student.onboarding_complete:
        # Not in the queue yet: there are no photos to reject (decision of 13 Dec 2026).
        raise ApiError(400, ErrorCode.INVALID_ONBOARDING, ONBOARDING_INCOMPLETE_MESSAGE)
    student.verification_status = VerificationStatus.REVOKED
    student.rejection_code = code
    student.rejection_message = message
    student.rejected_at = now_utc()
    student.rejected_by = actor.id
    await session.flush()
    await record_audit(
        session,
        actor=actor,
        action=AuditAction.ID_REJECTED,
        target_type=AuditTarget.USER,
        target_id=student.id,
        before={"verification_status": current},
        after={"verification_status": VerificationStatus.REVOKED},
        extra={"reason_code": code, "reason": message},
    )
    await enqueue_email(
        session,
        to_email=student.email,
        template=EmailTemplate.VERIFICATION_REVOKED,
        payload={
            "full_name": student.full_name,
            "reason": message,
            "reason_code": code,
            "reupload_path": REUPLOAD_PATH,
        },
    )


async def reject_student(
    session: AsyncSession,
    *,
    actor: User,
    user_id: uuid.UUID,
    reason_code: RejectionCode | None = None,
    reason: str | None = None,
    expected_status: VerificationStatus | None = None,
) -> AdminStudent:
    """Reject one waiting student in one transaction and return the updated item (#40).

    Locks the student ``FOR NO KEY UPDATE`` (``404 NOT_FOUND`` for staff and unknown ids), refuses
    a stale ``expected_status`` with ``409 INVALID_STATUS_TRANSITION``, then
    ``reject_locked_student``. Commits at the end; any error rolls the status change, audit row
    and email back together.
    """
    student = await users_repo.get_student_for_no_key_update(session, user_id)
    if student is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, NOT_FOUND_MESSAGE)
    today = today_ist()
    if expected_status is not None and expected_status != effective_status(student, today):
        raise ApiError(409, ErrorCode.INVALID_STATUS_TRANSITION, INVALID_STATUS_TRANSITION_MESSAGE)
    await reject_locked_student(
        session,
        actor=actor,
        student=student,
        today=today,
        reason_code=reason_code,
        reason=reason,
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        if (mapped := map_integrity_error(exc)) is None:
            raise
        raise mapped from exc
    return await get_student_detail(session, user_id)
