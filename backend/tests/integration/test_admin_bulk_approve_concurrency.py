"""Bulk approval racing other ID check actions, with real transactions (#41).

A bulk approval locks its whole batch ``ORDER BY id FOR NO KEY UPDATE`` before changing anyone,
and every single approve or reject locks the one student first, so the two serialise on that
student's row: exactly one wins and nobody deadlocks. The loser of a single action gets
``409 INVALID_STATUS_TRANSITION``; a student the batch loses is listed as ``NOT_PENDING`` while
the rest of the batch is still approved.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError
from app.models import AuditLog, EmailOutbox, User
from app.models.enums import Role, VerificationStatus
from app.schemas.admin_users import BulkApproveResult, BulkApproveStudent
from app.services import admin_users as admin_users_service
from tests.conftest import CommittedDb, run_concurrently
from tests.factories import make_settings, make_staff, make_student

pytestmark = [pytest.mark.db, pytest.mark.slow]

S = VerificationStatus
Action = Callable[[AsyncSession, User], Awaitable[Any]]


async def _setup(
    committed_db: CommittedDb, students: int
) -> tuple[uuid.UUID, uuid.UUID, list[tuple[uuid.UUID, datetime]]]:
    async with committed_db.session() as session:
        await make_settings(session)
        first = await make_staff(session)
        second = await make_staff(session, role=Role.RECEPTION_ADMIN)
        rows = [await make_student(session, status=S.PENDING) for _ in range(students)]
        await session.commit()
        picked = []
        for row in rows:
            assert row.id_card_uploaded_at is not None
            picked.append((row.id, row.id_card_uploaded_at))
        return first.id, second.id, picked


def _bulk(picked: Sequence[tuple[uuid.UUID, datetime]]) -> Action:
    entries = [
        BulkApproveStudent(user_id=user_id, expected_id_card_uploaded_at=uploaded_at)
        for user_id, uploaded_at in picked
    ]

    async def run(session: AsyncSession, actor: User) -> BulkApproveResult:
        return await admin_users_service.bulk_approve_students(
            session, actor=actor, students=entries
        )

    return run


def _reject(student_id: uuid.UUID) -> Action:
    async def run(session: AsyncSession, actor: User) -> Any:
        return await admin_users_service.reject_student(
            session,
            actor=actor,
            user_id=student_id,
            reason="Retake the photo.",
            expected_status=S.PENDING,
        )

    return run


async def _as(
    committed_db: CommittedDb, barrier: asyncio.Barrier, actor_id: uuid.UUID, action: Action
) -> Any:
    async with committed_db.session() as session:
        actor = await session.get(User, actor_id)
        assert actor is not None
        await barrier.wait()  # both transactions are open before either locks a student
        return await action(session, actor)


async def _state(committed_db: CommittedDb, student_id: uuid.UUID) -> tuple[Any, int, int]:
    async with committed_db.session() as session:
        student = await session.get(User, student_id)
        assert student is not None
        audits = await session.scalar(
            select(func.count()).where(AuditLog.target_id == str(student_id))
        )
        emails = await session.scalar(
            select(func.count()).where(EmailOutbox.to_email == student.email)
        )
        return student.verification_status, audits or 0, emails or 0


@pytest.mark.parametrize("order", ["bulk_first", "reject_first"])
async def test_a_bulk_approval_racing_a_rejection_of_one_student_leaves_one_winner(
    committed_db: CommittedDb, order: str
) -> None:
    first, second, picked = await _setup(committed_db, students=5)
    contested = picked[2][0]
    barrier = asyncio.Barrier(2)
    runs = [(first, _bulk(picked)), (second, _reject(contested))]
    if order == "reject_first":
        runs.reverse()

    results = await run_concurrently(
        *(_as(committed_db, barrier, actor, action) for actor, action in runs)
    )

    bulk_results = [r for r in results if isinstance(r, BulkApproveResult)]
    reject_results = [r for r in results if not isinstance(r, BulkApproveResult)]
    assert len(bulk_results) == 1, results
    bulk_result, reject_result = bulk_results[0], reject_results[0]
    assert not isinstance(reject_result, BaseException) or isinstance(reject_result, ApiError)
    others = [user_id for user_id, _ in picked if user_id != contested]
    assert {item.id for item in bulk_result.approved} >= set(others)
    status, audits, emails = await _state(committed_db, contested)
    assert (audits, emails) == (1, 1)  # exactly one of the two changed the student
    if isinstance(reject_result, ApiError):
        # The batch locked the student first and approved them; the rejection was stale.
        assert (reject_result.status_code, reject_result.error_code) == (
            409,
            "INVALID_STATUS_TRANSITION",
        )
        assert status == S.APPROVED
        assert bulk_result.approved_count == 5
        assert bulk_result.skipped == []
    else:
        # The rejection won; the batch skips only that student and approves the other four.
        assert reject_result.verification_status == S.REVOKED
        assert status == S.REVOKED
        assert bulk_result.approved_count == 4
        assert [(item.id, item.reason) for item in bulk_result.skipped] == [
            (contested, "NOT_PENDING")
        ]
    for user_id in others:
        assert await _state(committed_db, user_id) == (S.APPROVED, 1, 1)


async def test_two_overlapping_batches_approve_each_student_once_without_deadlock(
    committed_db: CommittedDb,
) -> None:
    """The two batches name the shared students in opposite orders; the ``ORDER BY id`` lock
    makes the second batch wait for the first instead of deadlocking."""
    first, second, picked = await _setup(committed_db, students=8)
    one = picked[:6]
    other = list(reversed(picked[2:]))
    barrier = asyncio.Barrier(2)

    results = await run_concurrently(
        _as(committed_db, barrier, first, _bulk(one)),
        _as(committed_db, barrier, second, _bulk(other)),
    )

    assert all(isinstance(r, BulkApproveResult) for r in results), results
    batches = [r for r in results if isinstance(r, BulkApproveResult)]
    approved = [item.id for batch in batches for item in batch.approved]
    assert sorted(approved) == sorted(user_id for user_id, _ in picked)  # each exactly once
    skipped = [item for batch in batches for item in batch.skipped]
    assert {item.reason for item in skipped} <= {"NOT_PENDING"}
    assert len(skipped) == 4  # the four students both batches named
    for user_id, _ in picked:
        assert await _state(committed_db, user_id) == (S.APPROVED, 1, 1)
