"""Emails queued in the same transaction as the change that triggers them (ADR-005)."""

from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, validates

from app.core.time import now_utc
from app.db.base import Base, CreatedAt, UUIDPrimaryKey, enum_column
from app.models.enums import EmailStatus, EmailTemplate


class EmailOutbox(UUIDPrimaryKey, CreatedAt, Base):
    """One queued email; the worker (#74) sends ``PENDING`` rows and records the outcome.

    ``payload`` holds only the template's variables (first name, court, time, reason, links).
    ``last_error`` must never contain SMTP credentials.
    """

    __tablename__ = "email_outbox"
    __table_args__ = (
        # CHECK names get the "ck_email_outbox_" prefix from the naming convention.
        CheckConstraint(
            "template IN ('VERIFICATION_APPROVED', 'VERIFICATION_REVOKED', "
            "'VERIFICATION_EXPIRING', 'BOOKING_CANCELLED_BY_ADMIN')",
            name="template",
        ),
        CheckConstraint("status IN ('PENDING', 'SENT', 'FAILED')", name="status"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        CheckConstraint("to_email = lower(to_email)", name="to_email_lowercase"),
        # The worker's claim query: due PENDING rows in next_attempt_at order.
        Index(
            "idx_email_outbox_pending",
            "next_attempt_at",
            postgresql_where=text("status = 'PENDING'"),
        ),
        # The worker's send-budget counts (SENT in the last minute / 24 hours).
        Index(
            "idx_email_outbox_sent_at",
            "sent_at",
            postgresql_where=text("status = 'SENT'"),
        ),
    )

    to_email: Mapped[str] = mapped_column(String(320))
    template: Mapped[EmailTemplate] = mapped_column(enum_column(EmailTemplate, 40))
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        default=dict,
        server_default=text("'{}'"),
    )
    status: Mapped[EmailStatus] = mapped_column(
        enum_column(EmailStatus, 10),
        default=EmailStatus.PENDING,
        server_default=text("'PENDING'"),
    )
    attempts: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    # Python default for ORM inserts (frozen test clocks apply), server default for raw SQL.
    next_attempt_at: Mapped[datetime] = mapped_column(default=now_utc, server_default=func.now())
    last_error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None]

    @validates("to_email")
    def _normalize_to_email(self, _key: str, value: str) -> str:
        """Store the address stripped and lowercase (``ck_email_outbox_to_email_lowercase``)."""
        return value.strip().lower()
