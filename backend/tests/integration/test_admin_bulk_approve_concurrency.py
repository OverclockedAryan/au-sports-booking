"""Bulk approval against other ID check actions, with real transactions (#41).

A bulk approval locks its whole batch ``ORDER BY id FOR NO KEY UPDATE`` before changing anyone,
and every single approve or reject locks the one student first, so the two serialise on that
student's row: exactly one changes the student and nobody deadlocks. The loser of a single action
gets ``409 INVALID_STATUS_TRANSITION``; a student the batch loses is listed as ``NOT_PENDING``
while the rest of the batch is still approved.

The order is forced, not left to timing: a holder session locks the contested student, each
action is started only once PostgreSQL reports the previous one waiting on that lock (so they
queue on the row in that order), and then the holder lets go. Also here, because it needs real
commits: an unexpected error part-way through a batch rolls the whole batch back.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError, ErrorCode
from app.models import AuditLog, EmailOutbox, User
from app.models.enums import Role, VerificationStatus
from app.schemas.admin_users import AdminStudent, BulkApproveResult, BulkApproveStudent
from app.services import admin_users as admin_users_service
from tests.concurrency.harness import LOCK_WAIT_TIMEOUT_SECONDS, wait_until_lock_waiters
from tests.conftest import CommittedDb, run_concurrently
from tests.factories import make_settings, make_staff, make_student

pytestmark = [pytest.mark.db, pytest.mark.slow]

S = VerificationStatus
Action = Callable[[AsyncSession, User], Awaitable[Any]]
LOCK_STUDENT = "SELECT id FROM users WHERE id = :id FOR NO KEY UPDATE"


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
    async def run(session: AsyncSession, actor: User) -> AdminStudent:
        return await admin_users_service.reject_student(
            session,
            actor=actor,
            user_id=student_id,
            reason="Retake the photo.",
            expected_status=S.PENDING,
        )

    return run


def _approve(student_id: uuid.UUID) -> Action:
    async def run(session: AsyncSession, actor: User) -> AdminStudent:
        return await admin_users_service.approve_student(
            session, actor=actor, user_id=student_id, expected_status=S.PENDING
        )

    return run


async def _run(committed_db: CommittedDb, actor_id: uuid.UUID, action: Action) -> Any:
    async with committed_db.session() as session:
        actor = await session.get(User, actor_id)
        assert actor is not None
        return await action(session, actor)


async def _in_lock_order(
    committed_db: CommittedDb,
    contested: uuid.UUID,
    runs: Sequence[tuple[uuid.UUID, Action]],
) -> list[Any]:
    """Run ``runs`` so that they take ``contested``'s row lock in the order given.

    Returns each run's result or the exception it raised, in the same order.
    """
    tasks: list[asyncio.Task[Any]] = []
    async with committed_db.session() as holder:
        await holder.execute(text(LOCK_STUDENT), {"id": contested})
        for waiting, (actor_id, action) in enumerate(runs, start=1):
            tasks.append(asyncio.create_task(_run(committed_db, actor_id, action)))
            await wait_until_lock_waiters(committed_db.engine, waiting)
        await holder.rollback()  # the first waiter gets the row, the next one waits for it
    async with asyncio.timeout(LOCK_WAIT_TIMEOUT_SECONDS):
        return await asyncio.gather(*tasks, return_exceptions=True)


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


async def _approval_rows(committed_db: CommittedDb, student_id: uuid.UUID) -> list[AuditLog]:
    async with committed_db.session() as session:
        stmt = select(AuditLog).where(
            AuditLog.target_id == str(student_id), AuditLog.action_type == "ID_APPROVED"
        )
        return list((await session.scalars(stmt)).all())


async def _approval_emails(committed_db: CommittedDb, student_id: uuid.UUID) -> int:
    async with committed_db.session() as session:
        student = await session.get(User, student_id)
        assert student is not None
        count = await session.scalar(
            select(func.count()).where(
                EmailOutbox.to_email == student.email,
                EmailOutbox.template == "VERIFICATION_APPROVED",
            )
        )
        return count or 0


def _stale(result: Any) -> None:
    assert isinstance(result, ApiError), result
    assert (result.status_code, result.error_code) == (409, "INVALID_STATUS_TRANSITION")


@pytest.mark.parametrize("bulk_first", [True, False], ids=["bulk_first", "reject_first"])
async def test_a_bulk_approval_and_a_rejection_of_one_student_serialise(
    committed_db: CommittedDb, bulk_first: bool
) -> None:
    first, second, picked = await _setup(committed_db, students=5)
    contested = picked[2][0]
    bulk, reject = (first, _bulk(picked)), (second, _reject(contested))

    if bulk_first:
        bulk_result, reject_result = await _in_lock_order(committed_db, contested, [bulk, reject])
    else:
        reject_result, bulk_result = await _in_lock_order(committed_db, contested, [reject, bulk])

    assert isinstance(bulk_result, BulkApproveResult), bulk_result
    others = [user_id for user_id, _ in picked if user_id != contested]
    if bulk_first:
        # The batch got the student first and approved them; the rejection was then stale.
        _stale(reject_result)
        assert bulk_result.approved_count == 5
        assert bulk_result.skipped == []
        assert await _state(committed_db, contested) == (S.APPROVED, 1, 1)
    else:
        # The rejection got the student first; the batch skips only that student.
        assert isinstance(reject_result, AdminStudent), reject_result
        assert reject_result.verification_status == S.REVOKED
        assert [item.id for item in bulk_result.approved] == others
        assert [(item.id, item.reason) for item in bulk_result.skipped] == [
            (contested, "NOT_PENDING")
        ]
        assert await _state(committed_db, contested) == (S.REVOKED, 1, 1)
    for user_id in others:
        assert await _state(committed_db, user_id) == (S.APPROVED, 1, 1)


@pytest.mark.parametrize("bulk_first", [True, False], ids=["bulk_first", "single_first"])
async def test_a_bulk_and_a_single_approval_of_one_student_approve_once(
    committed_db: CommittedDb, bulk_first: bool
) -> None:
    first, second, picked = await _setup(committed_db, students=5)
    contested = picked[2][0]
    bulk, single = (first, _bulk(picked)), (second, _approve(contested))

    if bulk_first:
        bulk_result, single_result = await _in_lock_order(committed_db, contested, [bulk, single])
    else:
        single_result, bulk_result = await _in_lock_order(committed_db, contested, [single, bulk])

    assert isinstance(bulk_result, BulkApproveResult), bulk_result
    approvals = await _approval_rows(committed_db, contested)
    assert len(approvals) == 1
    assert await _approval_emails(committed_db, contested) == 1
    assert await _state(committed_db, contested) == (S.APPROVED, 1, 1)
    if bulk_first:
        _stale(single_result)
        assert bulk_result.approved_count == 5
        assert (approvals[0].actor_id, approvals[0].details.get("bulk")) == (first, True)
    else:
        assert isinstance(single_result, AdminStudent), single_result
        assert single_result.verification_status == S.APPROVED
        assert bulk_result.approved_count == 4
        assert [(item.id, item.reason) for item in bulk_result.skipped] == [
            (contested, "NOT_PENDING")
        ]
        assert (approvals[0].actor_id, approvals[0].details.get("bulk")) == (second, None)


async def test_two_overlapping_batches_approve_each_student_once_without_deadlock(
    committed_db: CommittedDb,
) -> None:
    """The two batches name the shared students in opposite orders and start together. Both
    finish and each student is approved exactly once, which shows the batch does not lock its
    students one by one in request order (two such batches could deadlock)."""
    first, second, picked = await _setup(committed_db, students=8)
    one = picked[:6]
    other = list(reversed(picked[2:]))
    barrier = asyncio.Barrier(2)

    async def run(actor_id: uuid.UUID, action: Action) -> Any:
        async with committed_db.session() as session:
            actor = await session.get(User, actor_id)
            assert actor is not None
            await barrier.wait()  # both transactions are open before either locks a student
            return await action(session, actor)

    results = await run_concurrently(run(first, _bulk(one)), run(second, _bulk(other)))

    assert all(isinstance(r, BulkApproveResult) for r in results), results
    batches = [r for r in results if isinstance(r, BulkApproveResult)]
    approved = [item.id for batch in batches for item in batch.approved]
    assert sorted(approved) == sorted(user_id for user_id, _ in picked)  # each exactly once
    skipped = [item for batch in batches for item in batch.skipped]
    assert {item.reason for item in skipped} <= {"NOT_PENDING"}
    assert len(skipped) == 4  # the four students both batches named
    for user_id, _ in picked:
        assert await _state(committed_db, user_id) == (S.APPROVED, 1, 1)


@pytest.mark.parametrize(
    "error",
    [
        ApiError(409, ErrorCode.INVALID_STATUS_TRANSITION, "Not a skip reason."),
        RuntimeError("database went away"),
    ],
    ids=["unexpected_api_error", "unexpected_exception"],
)
async def test_an_unexpected_error_rolls_the_whole_batch_back(
    committed_db: CommittedDb, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Only ``ID_PHOTOS_CHANGED`` and ``INVALID_ONBOARDING`` skip one student. Any other error on
    the second student fails the request (the route answers with that error, or ``500``), and the
    first student's approval, audit row and email, already flushed, are never committed."""
    first, _, picked = await _setup(committed_db, students=3)
    original = admin_users_service.approve_locked_student
    calls = 0

    async def fail_on_the_second(session: AsyncSession, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise error
        return await original(session, **kwargs)

    monkeypatch.setattr(admin_users_service, "approve_locked_student", fail_on_the_second)

    with pytest.raises(type(error)):
        await _run(committed_db, first, _bulk(picked))

    assert calls == 2
    for user_id, _ in picked:
        assert await _state(committed_db, user_id) == (S.PENDING, 0, 0)
    async with committed_db.session() as session:
        assert await session.scalar(select(func.count()).select_from(AuditLog)) == 0
        assert await session.scalar(select(func.count()).select_from(EmailOutbox)) == 0


async def test_new_photos_committed_while_the_batch_waits_skip_only_that_student(
    committed_db: CommittedDb,
) -> None:
    """The student re-uploads (onboarding locks their row and changes ``id_card_uploaded_at``)
    while the batch waits for that row. The batch re-reads the row under its lock, sees photos
    the approver never saw and skips only that student as ``PHOTOS_CHANGED``."""
    first, _, picked = await _setup(committed_db, students=4)
    contested, seen = picked[1]
    async with committed_db.session() as uploader:
        await uploader.execute(text(LOCK_STUDENT), {"id": contested})
        task = asyncio.create_task(_run(committed_db, first, _bulk(picked)))
        await wait_until_lock_waiters(committed_db.engine, 1)
        await uploader.execute(
            update(User)
            .where(User.id == contested)
            .values(id_card_uploaded_at=seen + timedelta(minutes=1))
        )
        await uploader.commit()
    async with asyncio.timeout(LOCK_WAIT_TIMEOUT_SECONDS):
        result = await task

    assert isinstance(result, BulkApproveResult), result
    assert [(item.id, item.reason) for item in result.skipped] == [(contested, "PHOTOS_CHANGED")]
    assert [item.id for item in result.approved] == [u for u, _ in picked if u != contested]
    assert await _state(committed_db, contested) == (S.PENDING, 0, 0)


async def test_a_batch_racing_rejections_of_all_its_students_never_deadlocks(
    committed_db: CommittedDb,
) -> None:
    """Ten single rejections (each locks one student, in reverse id order of starting) race a
    batch that locks all ten. Nobody deadlocks, and each student is changed exactly once: by the
    batch (the rejection is then stale) or by the rejection (the batch lists them NOT_PENDING)."""
    first, second, picked = await _setup(committed_db, students=10)
    order = list(reversed(picked))
    barrier = asyncio.Barrier(len(order) + 1)

    async def run(actor_id: uuid.UUID, action: Action) -> Any:
        async with committed_db.session() as session:
            actor = await session.get(User, actor_id)
            assert actor is not None
            await barrier.wait()  # every transaction is open before anyone locks a student
            return await action(session, actor)

    bulk_result, *rejections = await run_concurrently(
        run(first, _bulk(picked)), *(run(second, _reject(user_id)) for user_id, _ in order)
    )

    assert isinstance(bulk_result, BulkApproveResult), bulk_result
    approved = {item.id for item in bulk_result.approved}
    skipped = {item.id: item.reason for item in bulk_result.skipped}
    assert set(skipped.values()) <= {"NOT_PENDING"}
    assert approved | set(skipped) == {user_id for user_id, _ in picked}
    for (user_id, _), outcome in zip(order, rejections, strict=True):
        if user_id in approved:
            _stale(outcome)
            assert await _state(committed_db, user_id) == (S.APPROVED, 1, 1)
        else:
            assert isinstance(outcome, AdminStudent), outcome
            assert await _state(committed_db, user_id) == (S.REVOKED, 1, 1)
