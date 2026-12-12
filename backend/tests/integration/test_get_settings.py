"""get_settings reads system_settings from PostgreSQL on every request, never from a cache (#17).

Each request opens its own session through the real ``get_session`` dependency. The sessions are
bound to one connection that holds an outer transaction (SAVEPOINT per session, like
``db_session``), so nothing the requests commit outlives the test.
"""

from collections.abc import AsyncIterator
from typing import Annotated

import httpx
import pytest
from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, async_sessionmaker

from app.api.deps import get_session, get_settings
from app.models import SystemSettings

pytestmark = pytest.mark.db


def _make_app(connection: AsyncConnection) -> FastAPI:
    app = FastAPI()
    app.state.session_factory = async_sessionmaker(
        connection,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )

    @app.get("/rules")
    async def read_rules(
        settings: Annotated[SystemSettings, Depends(get_settings)],
    ) -> dict[str, object]:
        return {
            "no_show_after_mins": settings.no_show_after_mins,
            "id_approver_roles": settings.id_approver_roles,
        }

    @app.put("/rules/no-show-after/{minutes}")
    async def save_no_show_after(
        minutes: int,
        settings: Annotated[SystemSettings, Depends(get_settings)],
        session: Annotated[AsyncSession, Depends(get_session)],
    ) -> dict[str, int]:
        settings.no_show_after_mins = minutes
        await session.commit()
        return {"no_show_after_mins": minutes}

    return app


@pytest.fixture
async def connection(migrated_engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """A connection with the default settings row inside a transaction rolled back afterwards."""
    async with migrated_engine.connect() as conn:
        outer = await conn.begin()
        try:
            await conn.execute(text("INSERT INTO system_settings (id) VALUES (1)"))
            yield conn
        finally:
            await outer.rollback()


@pytest.fixture
async def client(connection: AsyncConnection) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_make_app(connection)),
        base_url="http://testserver",
    ) as client:
        yield client


async def test_a_change_saved_in_one_request_is_visible_in_the_next(
    client: httpx.AsyncClient, connection: AsyncConnection
) -> None:
    before = await client.get("/rules")
    assert before.json()["no_show_after_mins"] == 10

    saved = await client.put("/rules/no-show-after/25")
    assert saved.status_code == 200
    # The save reached the database, not just an object a cache might hand out again.
    stored = await connection.scalar(text("SELECT no_show_after_mins FROM system_settings"))
    assert stored == 25

    after = await client.get("/rules")
    assert after.json()["no_show_after_mins"] == 25


async def test_a_change_made_outside_the_app_is_visible_in_the_next_request(
    client: httpx.AsyncClient, connection: AsyncConnection
) -> None:
    before = await client.get("/rules")
    assert before.json() == {
        "no_show_after_mins": 10,
        "id_approver_roles": ["super_admin", "reception_admin"],
    }

    # E.g. a Super admin saving Booking rules through another API worker.
    await connection.execute(
        text(
            "UPDATE system_settings SET no_show_after_mins = 0, id_approver_roles = '{super_admin}'"
        )
    )

    after = await client.get("/rules")
    assert after.json() == {"no_show_after_mins": 0, "id_approver_roles": ["super_admin"]}
