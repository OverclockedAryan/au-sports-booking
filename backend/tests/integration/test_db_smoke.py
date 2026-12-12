"""Smoke test that CI provides the expected PostgreSQL major version."""

import os

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


@pytest.mark.db
async def test_postgres_is_version_16() -> None:
    database_url = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not database_url:
        pytest.skip("TEST_DATABASE_URL / DATABASE_URL is not set; needs a live PostgreSQL.")

    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            version = (await conn.execute(text("SELECT version()"))).scalar_one()
    finally:
        await engine.dispose()

    assert version.startswith("PostgreSQL 16")
