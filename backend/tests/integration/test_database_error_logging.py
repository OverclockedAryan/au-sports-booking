"""An unmapped database error becomes a 500 whose log line carries no row values (#21).

Rule 10: no names, emails or other personal data in logs. The test session's engine does not set
``hide_parameters``, so the exception text really contains the email, the name and PostgreSQL's
``DETAIL`` line; only the JSON formatter keeps them out of the log.
"""

import json
import logging
import traceback

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.core.logging import configure_logging
from app.db.errors import map_integrity_error
from tests.conftest import TEST_BASE_URL
from tests.factories import make_student

pytestmark = pytest.mark.db

# Referenced by name below: a literal in a source line would show up in the traceback frames.
EMAIL = "aarav.patel@ahduni.edu.in"
NAME = "Aarav Patel"
PATH = "/api/v1/test/duplicate-student"


def _router(session: AsyncSession) -> APIRouter:
    router = APIRouter()

    @router.get("/test/duplicate-student")
    async def add_duplicate_student() -> None:
        # What a service does: map the violation, re-raise what has no API meaning.
        try:
            await make_student(session, email=EMAIL, full_name=NAME)
        except IntegrityError as exc:
            mapped = map_integrity_error(exc)
            if mapped is None:
                raise
            raise mapped from exc

    return router


async def test_duplicate_email_500_logs_no_email_name_or_detail(
    db_session: AsyncSession,
    test_app: FastAPI,
    test_config: AppConfig,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    await make_student(db_session, email=EMAIL, full_name=NAME)
    test_app.include_router(_router(db_session), prefix="/api/v1")
    # The app's own logging setup, writing to the captured stdout.
    configure_logging(test_config.LOG_LEVEL)
    capsys.readouterr()

    transport = httpx.ASGITransport(app=test_app, raise_app_exceptions=False)
    with caplog.at_level(logging.ERROR, logger="app.core.errors"):
        async with httpx.AsyncClient(transport=transport, base_url=TEST_BASE_URL) as client:
            resp = await client.get(PATH)

    assert resp.status_code == 500
    assert resp.json()["error_code"] == "SERVER_ERROR"
    assert EMAIL not in resp.text

    # Python's default formatting of the logged exception would print the row values.
    [record] = [r for r in caplog.records if r.name == "app.core.errors"]
    assert record.exc_info is not None
    logged = record.exc_info[1]
    assert logged is not None
    default_text = "".join(traceback.format_exception(logged))
    for leaked in (EMAIL, NAME, "DETAIL", "[parameters", "[SQL"):
        assert leaked in default_text

    out = capsys.readouterr().out
    for leaked in (EMAIL, NAME, "DETAIL", "[parameters", "[SQL"):
        assert leaked not in out
    [entry] = [
        json.loads(line)
        for line in out.splitlines()
        if line.strip() and json.loads(line)["logger"] == "app.core.errors"
    ]
    assert entry["msg"] == "Unhandled server exception"
    assert "Traceback (most recent call last):" in entry["exc"]
    assert "sqlstate=23505 constraint=uq_users_email" in entry["exc"]
