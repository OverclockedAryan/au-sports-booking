"""Shared FastAPI dependencies for API routes."""

from datetime import datetime
from typing import Annotated, cast

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.core.time import now_ist
from app.db.session import get_session
from app.models.system_settings import SystemSettings
from app.repositories.system_settings import get_system_settings


def get_app_config(request: Request) -> AppConfig:
    """Return the AppConfig attached to the FastAPI application state."""
    return cast(AppConfig, request.app.state.config)


async def get_settings(session: Annotated[AsyncSession, Depends(get_session)]) -> SystemSettings:
    """Return the ``system_settings`` row, loaded from the database for this request.

    Never cached across requests, so a Super admin's change applies from the next request
    (permissions.md §4). It uses the request's session, so a handler that later needs the row
    locked can call ``get_system_settings_for_update(session)`` on the same session.
    """
    return await get_system_settings(session)


def get_now() -> datetime:
    """Return "now" in IST (timezone-aware) for rules that compare against the clock.

    Tests freeze time with ``app.dependency_overrides[get_now]``; services take ``now`` as an
    argument rather than calling the clock themselves. Never trust a client-supplied time.
    """
    return now_ist()


__all__ = ["get_app_config", "get_now", "get_session", "get_settings"]
