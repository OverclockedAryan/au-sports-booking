"""ID checks endpoints under ``/admin/users`` (api-design.md "ID Checks"; #38).

Every route needs ``REVIEW_IDS`` (ID approvers: Super admin, plus Reception admin while listed in
``id_approver_roles``). #39 adds approve, #40 reject, #41 bulk approve.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audit import audit_actions
from app.api.deps import get_session
from app.auth.dependencies import NO_STORE, get_current_user
from app.auth.permissions import Permission, require_permission
from app.models.enums import AuditAction
from app.models.user import User
from app.repositories.users import StudentListStatus
from app.schemas.admin_users import (
    AdminStudent,
    AdminStudentList,
    ApproveStudentRequest,
    BulkApproveRequest,
    BulkApproveResult,
    StatusChangeRequest,
)
from app.services import admin_users as admin_users_service

router = APIRouter(
    prefix="/admin/users",
    tags=["admin-users"],
    dependencies=[Depends(require_permission(Permission.REVIEW_IDS))],
)

MAX_PAGE_SIZE = 100
# The service enforces 2-100 characters after trimming; this only bounds what is read at all.
MAX_RAW_QUERY_LENGTH = 200


@router.get(
    "",
    response_model=AdminStudentList,
    summary="ID checks: students by status, searchable, with the waiting-queue header",
)
async def list_students(
    session: Annotated[AsyncSession, Depends(get_session)],
    response: Response,
    status: Annotated[StudentListStatus, Query()] = StudentListStatus.PENDING,
    expiring_within_days: Annotated[int | None, Query(ge=1, le=365)] = None,
    q: Annotated[str | None, Query(max_length=MAX_RAW_QUERY_LENGTH)] = None,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 25,
) -> AdminStudentList:
    """Students only. ``PENDING`` is the waiting queue, oldest first. ID approvers only."""
    response.headers["Cache-Control"] = NO_STORE
    return await admin_users_service.list_students(
        session,
        status=status,
        expiring_within_days=expiring_within_days,
        q=q,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{user_id}",
    response_model=AdminStudent,
    summary="One student's ID check record",
)
async def get_student(
    user_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    response: Response,
) -> AdminStudent:
    """``404 NOT_FOUND`` for staff and unknown ids. ID approvers only."""
    response.headers["Cache-Control"] = NO_STORE
    return await admin_users_service.get_student_detail(session, user_id)


@router.patch(
    "/{user_id}/status",
    response_model=AdminStudent,
    summary="Approve an ID, or reject it with a reason the student reads",
    openapi_extra=audit_actions(AuditAction.ID_APPROVED, AuditAction.ID_REJECTED),
)
async def change_student_status(
    user_id: uuid.UUID,
    body: StatusChangeRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    actor: Annotated[User, Depends(get_current_user)],
    response: Response,
) -> AdminStudent:
    """``status`` ``APPROVED`` approves a ``PENDING``, ``REVOKED`` or ``EXPIRED`` student;
    ``REVOKED`` rejects a ``PENDING`` student's ID (#40).

    ``404 NOT_FOUND`` (staff, unknown id), ``409 INVALID_STATUS_TRANSITION`` (not in a state the
    change starts from, or ``expected_status`` is stale). Approve: ``409 ID_PHOTOS_CHANGED`` (new
    photos since ``expected_id_card_uploaded_at``), ``400 INVALID_ONBOARDING`` (details or photos
    missing), ``400 VERIFICATION_EXPIRY_REQUIRED`` (a typed ``verified_until`` before today or
    more than 10 years ahead; without one it is today + ``verification_validity_months``, 6 by
    default, ADR-012).
    Reject: ``422 VALIDATION_ERROR`` (missing or badly sized ``reason``).
    """
    response.headers["Cache-Control"] = NO_STORE
    if isinstance(body, ApproveStudentRequest):
        return await admin_users_service.approve_student(
            session,
            actor=actor,
            user_id=user_id,
            verified_until=body.verified_until,
            expected_status=body.expected_status,
            expected_id_card_uploaded_at=body.expected_id_card_uploaded_at,
        )
    return await admin_users_service.reject_student(
        session,
        actor=actor,
        user_id=user_id,
        reason_code=body.reason_code,
        reason=body.reason,
        expected_status=body.expected_status,
    )


@router.post(
    "/bulk-approve",
    response_model=BulkApproveResult,
    summary="Approve several waiting students at once",
    openapi_extra=audit_actions(AuditAction.ID_APPROVED),
)
async def bulk_approve(
    body: BulkApproveRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    actor: Annotated[User, Depends(get_current_user)],
    response: Response,
) -> BulkApproveResult:
    """Approve each listed ``PENDING`` student whose photos are the ones the approver saw.

    ``200`` even when some are skipped: each id is in ``approved`` or in ``skipped`` with
    ``NOT_FOUND`` (staff, unknown id), ``NOT_PENDING``, ``PHOTOS_CHANGED`` or ``INCOMPLETE``.
    ``400 VERIFICATION_EXPIRY_REQUIRED`` (a typed ``verified_until`` before today or more than 10
    years ahead; nothing changes), ``422 VALIDATION_ERROR`` (0 or more than 100 students, an id
    listed twice, or an ``expected_id_card_uploaded_at`` without a UTC offset).
    """
    response.headers["Cache-Control"] = NO_STORE
    return await admin_users_service.bulk_approve_students(
        session,
        actor=actor,
        students=body.students,
        verified_until=body.verified_until,
    )
