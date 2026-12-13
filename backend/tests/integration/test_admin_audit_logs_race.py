"""The Activity log read while a staff invitation is removed, with real transactions (#71).

``DELETE /admin/staff/{id}`` deletes an unused invitation and, in the same transaction, writes
``STAFF_REMOVED`` with the invitation's email as ``details.target_label``. A concurrent read of
the log looks the live user up first and the stored labels after, each statement seeing what
was committed before it began, so whichever moment the removal commits at, the invitation is
always labelled with its email and never as ``"user <id>"``. The interleaving is forced with
events around the live lookup, not left to timing.
"""

import asyncio
import uuid
from collections.abc import Callable, Collection
from typing import Any

import httpx
import pytest

from app.repositories import audit_targets
from app.repositories.audit_targets import UserName
from tests.concurrency.harness import Race
from tests.conftest import CommittedDb, run_concurrently
from tests.factories import make_settings, make_staff

pytestmark = [pytest.mark.db, pytest.mark.slow]

PATH = "/api/v1/admin/audit-logs"
EMAIL = "kunal.shah@ahduni.edu.in"
TIMEOUT = 10


async def _invite(committed_db: CommittedDb, race: Race) -> tuple[Any, str]:
    async with committed_db.session() as session:
        await make_settings(session)
        admin = await make_staff(session, full_name="Sonia Mehta")
        await session.commit()
    async with race.client(admin) as client:
        added = await client.post("/api/v1/admin/staff", json={"email": EMAIL, "role": "view_only"})
    assert added.status_code == 201, added.text
    return admin, added.json()["id"]


async def _remove(race: Race, admin: Any, staff_id: str) -> None:
    async with race.client(admin) as client:
        removed = await client.delete(f"/api/v1/admin/staff/{staff_id}")
    assert removed.status_code == 204, removed.text


def _pause_user_lookup(
    monkeypatch: pytest.MonkeyPatch, *, after_lookup: bool
) -> tuple[asyncio.Event, asyncio.Event]:
    """Make the log's live user lookup stop (before or after it runs) until ``go`` is set."""
    reached, go = asyncio.Event(), asyncio.Event()
    real: Callable[..., Any] = audit_targets.user_names

    async def paused(session: Any, ids: Collection[uuid.UUID]) -> dict[uuid.UUID, UserName]:
        if not after_lookup:
            reached.set()
            await asyncio.wait_for(go.wait(), timeout=TIMEOUT)
        found: dict[uuid.UUID, UserName] = await real(session, ids)
        if after_lookup:
            reached.set()
            await asyncio.wait_for(go.wait(), timeout=TIMEOUT)
        return found

    monkeypatch.setattr(audit_targets, "user_names", paused)
    return reached, go


@pytest.mark.parametrize("after_lookup", [False, True], ids=["before-lookup", "after-lookup"])
async def test_an_invitation_removed_mid_read_is_still_labelled_with_its_email(
    committed_db: CommittedDb, monkeypatch: pytest.MonkeyPatch, after_lookup: bool
) -> None:
    race = Race(committed_db.engine)
    admin, staff_id = await _invite(committed_db, race)
    reached, go = _pause_user_lookup(monkeypatch, after_lookup=after_lookup)

    async def read() -> httpx.Response:
        async with race.client(admin) as client:
            return await client.get(PATH, params={"target_id": staff_id})

    async def remove_while_the_read_waits() -> None:
        await asyncio.wait_for(reached.wait(), timeout=TIMEOUT)
        try:
            await _remove(race, admin, staff_id)  # committed while the read is mid-way
        finally:
            go.set()

    response, removed = await run_concurrently(read(), remove_while_the_read_waits())

    assert removed is None
    assert isinstance(response, httpx.Response)
    assert response.status_code == 200, response.text
    body = response.json()
    # The page query ran before the removal committed: only STAFF_ADDED is on it.
    assert [item["action_type"] for item in body["items"]] == ["STAFF_ADDED"]
    assert body["items"][0]["target_label"] == EMAIL
    assert body["items"][0]["summary"] == f"Sonia Mehta added {EMAIL} to staff as View only"
