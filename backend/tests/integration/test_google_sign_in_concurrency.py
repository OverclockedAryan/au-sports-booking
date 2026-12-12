"""Concurrent sign-ins for one new email create exactly one ``users`` row (#24).

These need real concurrent transactions, so they commit through their own sessions on
``migrated_engine`` instead of the rolled-back ``db_session``, and delete their row afterwards.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.auth.google import GoogleIdentity
from app.core.time import now_utc
from app.models.enums import Role, VerificationStatus
from app.models.user import User
from app.repositories import users as users_repo
from app.services.auth import sign_in_with_google
from tests.fake_google import FakeGoogleVerifier, au_identity

pytestmark = pytest.mark.db

PARALLEL_SIGN_INS = 5
TIMEOUT_SECONDS = 30
POLL_SECONDS = 0.02


class _BarrierVerifier:
    """Releases every caller at the same moment, so their inserts race."""

    def __init__(self, parties: int, identity: GoogleIdentity) -> None:
        self._barrier = asyncio.Barrier(parties)
        self._identity = identity

    async def verify(self, token: str) -> GoogleIdentity:
        await self._barrier.wait()
        return self._identity


@pytest.fixture
async def new_email(migrated_engine: AsyncEngine) -> AsyncIterator[str]:
    """An email no row has yet; its committed row is deleted after the test."""
    email = f"race.{uuid.uuid4().hex[:12]}@ahduni.edu.in"
    yield email
    async with migrated_engine.begin() as conn:
        await conn.execute(text("DELETE FROM users WHERE email = :email"), {"email": email})


async def _sign_in(engine: AsyncEngine, verifier: object) -> User:
    async with AsyncSession(engine, expire_on_commit=False) as session:
        return await sign_in_with_google(session, verifier, "token")  # type: ignore[arg-type]


async def _rows(engine: AsyncEngine, email: str) -> int:
    async with AsyncSession(engine) as session:
        statement = select(func.count()).select_from(User).where(User.email == email)
        return (await session.execute(statement)).scalar_one()


async def _wait_for_a_lock_wait(engine: AsyncEngine) -> None:
    """Return once some backend of this database is waiting on a lock."""
    query = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with engine.connect() as conn:
        for _ in range(int(TIMEOUT_SECONDS / POLL_SECONDS)):
            # The second connection may have opened after our first statistics
            # snapshot. Refresh it before polling again in the same transaction.
            await conn.execute(text("SELECT pg_stat_clear_snapshot()"))
            if (await conn.execute(query)).scalar_one():
                return
            await asyncio.sleep(POLL_SECONDS)
    raise AssertionError("the second sign-in never waited on the first one's insert")


async def test_parallel_sign_ins_for_a_new_email_create_one_row(
    migrated_engine: AsyncEngine, new_email: str
) -> None:
    verifier = _BarrierVerifier(PARALLEL_SIGN_INS, au_identity(email=new_email))

    async with asyncio.timeout(TIMEOUT_SECONDS):
        users = await asyncio.gather(
            *(_sign_in(migrated_engine, verifier) for _ in range(PARALLEL_SIGN_INS))
        )

    assert len({user.id for user in users}) == 1
    assert {(user.role, user.verification_status) for user in users} == {
        (Role.STUDENT, VerificationStatus.PENDING)
    }
    assert await _rows(migrated_engine, new_email) == 1


async def test_a_sign_in_waiting_on_an_uncommitted_insert_uses_that_row(
    migrated_engine: AsyncEngine, new_email: str
) -> None:
    # The double click, step by step: the first request has inserted the row but not committed
    # when the second one's INSERT ... ON CONFLICT runs. The second waits, then finds the row.
    async with AsyncSession(migrated_engine, expire_on_commit=False) as first:
        first_id = await users_repo.insert_user_if_absent(
            first,
            email=new_email,
            full_name="First Click",
            role=Role.STUDENT,
            verification_status=VerificationStatus.PENDING,
            last_sign_in_at=now_utc(),
        )
        assert first_id is not None
        second = asyncio.create_task(
            _sign_in(migrated_engine, FakeGoogleVerifier(au_identity(email=new_email)))
        )
        await _wait_for_a_lock_wait(migrated_engine)
        assert not second.done()
        await first.commit()

    async with asyncio.timeout(TIMEOUT_SECONDS):
        user = await second

    assert user.id == first_id
    # It took the existing-row path: the first request's name is kept.
    assert user.full_name == "First Click"
    assert await _rows(migrated_engine, new_email) == 1
