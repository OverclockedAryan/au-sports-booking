"""Append-only record of every staff mutation, with before/after values (logging.md)."""

import uuid
from typing import Any

from sqlalchemy import ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAt, UUIDPrimaryKey
from app.models.user import User


class AuditLog(UUIDPrimaryKey, CreatedAt, Base):
    """One staff mutation. Write rows with ``app.repositories.audit_logs.add_audit_log()``.

    The ``trg_audit_logs_append_only`` trigger (migration only) makes every ``UPDATE`` and
    ``DELETE`` fail with ``insufficient_privilege``, for every role. Because rows can never be
    changed or erased, ``details`` holds only what is needed: changed field values, ids and
    reasons, never ID photo paths, tokens, cookies or whole user rows.

    ``action_type`` and ``target_type`` hold ``AuditAction`` / ``AuditTarget`` values but are
    mapped as plain strings with no ``CHECK``, so rows written with an action this code no longer
    knows still load.
    """

    __tablename__ = "audit_logs"
    __table_args__ = (
        # Activity log filtered by staff member and action.
        Index("idx_audit_logs_actor_action", "actor_id", "action_type"),
    )

    # ON DELETE RESTRICT: a staff member referenced here is never deleted (database.md).
    actor_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT", name="fk_audit_logs_actor_id_users")
    )
    action_type: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str] = mapped_column(String(32))
    # A UUID or an integer id as text.
    target_id: Mapped[str] = mapped_column(String(64))
    # {"before": {...}, "after": {...}, "reason": "...", ...}
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'"),
    )

    actor: Mapped[User] = relationship()


# Activity log, newest first. Declared here because it needs the mixin's created_at column.
Index("idx_audit_logs_created", AuditLog.created_at.desc())
