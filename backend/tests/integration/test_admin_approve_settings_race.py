"""An approval while a Super admin is changing the renewal period, with real transactions (#148).

The settings API (#69) is not built yet; it will lock the row with
``get_system_settings_for_update`` while it saves. An approval reads the row without a lock, so
it never waits for (or deadlocks with) a settings save, never sees an uncommitted period, and the
next approval after the commit uses the new period.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import update

from app.core.time import today_ist
from app.models import SystemSettings, User
from app.models.enums import VerificationStatus
from app.repositories.system_settings import get_system_settings_for_update
from app.services import admin_users as admin_users_service
from app.services.verification import add_months
from tests.conftest import CommittedDb, run_concurrently
from tests.factories import make_settings, make_staff, make_student

pytestmark = [pytest.mark.db, pytest.mark.slow]

PENDING = VerificationStatus.PENDING


async def _setup(committed_db: CommittedDb) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    async with committed_db.session() as session:
        await make_settings(session)  # 6 months
        admin = await make_staff(session)
        first = await make_student(session, status=PENDING)
        second = await make_student(session, status=PENDING)
        await session.commit()
        return admin.id, first.id, second.id


async def _approve(committed_db: CommittedDb, admin_id: uuid.UUID, student_id: uuid.UUID) -> str:
    async with committed_db.session() as session:
        admin = await session.get(User, admin_id)
        assert admin is not None
        item = await admin_users_service.approve_student(
            session, actor=admin, user_id=student_id, expected_status=PENDING
        )
        assert item.verified_until is not None
        return item.verified_until.isoformat()


async def test_an_approval_never_waits_for_or_reads_an_uncommitted_period(
    committed_db: CommittedDb,
) -> None:
    admin_id, first_id, second_id = await _setup(committed_db)
    locked = asyncio.Event()
    approved = asyncio.Event()

    async def save_settings() -> None:
        async with committed_db.session() as session:
            settings = await get_system_settings_for_update(session)
            settings.verification_validity_months = 12
            await session.flush()  # written, locked, not committed
            locked.set()
            # The approval must finish while this transaction still holds the row lock.
            await asyncio.wait_for(approved.wait(), timeout=10)
            await session.commit()

    async def approve_during_the_save() -> str:
        await locked.wait()
        try:
            return await _approve(committed_db, admin_id, first_id)
        finally:
            approved.set()

    saved, during = await run_concurrently(save_settings(), approve_during_the_save())
    after = await _approve(committed_db, admin_id, second_id)

    today = today_ist()
    assert saved is None
    assert during == add_months(today, 6).isoformat()
    assert after == add_months(today, 12).isoformat()


async def test_a_committed_change_between_two_approvals_applies_to_the_second(
    committed_db: CommittedDb,
) -> None:
    admin_id, first_id, second_id = await _setup(committed_db)

    first = await _approve(committed_db, admin_id, first_id)
    async with committed_db.session() as session:
        await session.execute(update(SystemSettings).values(verification_validity_months=1))
        await session.commit()
    second = await _approve(committed_db, admin_id, second_id)

    assert first == add_months(today_ist(), 6).isoformat()
    assert second == add_months(today_ist(), 1).isoformat()
