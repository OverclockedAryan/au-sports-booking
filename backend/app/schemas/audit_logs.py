"""Activity log response: ``GET /api/v1/admin/audit-logs`` (api-design.md; #71).

Super admins only. Built by ``app.services.activity_log``. ``action_type`` and ``target_type``
are plain strings, not the enums, so rows written with an action this code no longer knows still
load. ``details`` is the stored JSON with secrets and ID photo paths masked.
"""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.models.enums import Role

__all__ = ["AuditLogItem", "AuditLogList"]


class _ResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AuditLogItem(_ResponseModel):
    """One staff change. Actor fields are the actor's *current* profile; all four are ``null``
    for a system action (CLI, worker)."""

    id: uuid.UUID
    actor_id: uuid.UUID | None
    actor_name: str | None
    actor_email: str | None
    actor_role: Role | None
    action_type: str
    target_type: str
    target_id: str
    # The stored details.target_label, else the target's current name, else
    # "<target_type> <target_id>".
    target_label: str
    # One plain-English sentence (app/services/audit_summaries.py).
    summary: str
    details: dict[str, Any]
    # ISO 8601 in IST.
    created_at: datetime


class AuditLogList(_ResponseModel):
    """A page of the Activity log, newest first."""

    items: list[AuditLogItem]
    total: int
    page: int
    page_size: int
