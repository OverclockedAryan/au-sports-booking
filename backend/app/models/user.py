"""Students and staff in one table (database.md ``users``; ADR-003, ADR-009)."""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.db.base import Base, CreatedAt, UUIDPrimaryKey, enum_column
from app.models.enums import STAFF_ROLES, RejectionCode, Role, VerificationStatus
from app.models.program import Program


class User(UUIDPrimaryKey, CreatedAt, Base):
    """A student or a staff member, identified by lowercase AU email.

    Role and verification status are read from this row on every request, never from the JWT.
    Staff rows are always ``APPROVED`` with no ``verified_until``; promoting a student must set
    both in the same UPDATE, and removing staff sets ``role = 'student'``,
    ``verification_status = 'PENDING'`` (database.md).
    """

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        # CHECK names get the "ck_users_" prefix from the naming convention.
        CheckConstraint(
            "role IN ('student', 'super_admin', 'reception_admin', 'view_only')",
            name="role",
        ),
        CheckConstraint(
            "verification_status IN ('PENDING', 'APPROVED', 'REVOKED', 'EXPIRED')",
            name="verification_status",
        ),
        # An approved student always has an expiry date; staff are exempt and never expire.
        CheckConstraint(
            "role <> 'student' OR verification_status <> 'APPROVED' OR verified_until IS NOT NULL",
            name="approved_student_has_expiry",
        ),
        CheckConstraint(
            "role = 'student' OR (verification_status = 'APPROVED' AND verified_until IS NULL)",
            name="staff_always_approved",
        ),
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        CheckConstraint(
            "rejection_code IS NULL OR rejection_code IN "
            "('PHOTO_UNCLEAR', 'NOT_AU_ID', 'NAME_MISMATCH', 'PROGRAM_YEAR_MISMATCH', 'OTHER')",
            name="rejection_code",
        ),
        # Daily expiry jobs and the "IDs waiting" count.
        Index("idx_users_status_verified_until", "verification_status", "verified_until"),
        # Staff & roles list and the last-Super-admin check.
        Index("idx_users_staff", "role", postgresql_where=text("role <> 'student'")),
    )

    email: Mapped[str] = mapped_column(String(320))
    # From Google; NULL for a staff member added on Staff & roles until their first sign-in.
    full_name: Mapped[str | None] = mapped_column(String(200))
    program_id: Mapped[int | None] = mapped_column(ForeignKey("programs.id", ondelete="RESTRICT"))
    # Plausibility is checked by the API (#34).
    admission_year: Mapped[int | None] = mapped_column(SmallInteger)
    role: Mapped[Role] = mapped_column(
        enum_column(Role, 20),
        default=Role.STUDENT,
        server_default=text("'student'"),
    )
    verification_status: Mapped[VerificationStatus] = mapped_column(
        enum_column(VerificationStatus, 10),
        default=VerificationStatus.PENDING,
        server_default=text("'PENDING'"),
    )
    # Required for APPROVED students, NULL for staff (see the CHECKs above).
    verified_until: Mapped[date | None]
    expiry_reminder_sent_at: Mapped[datetime | None]
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None]
    # Last ID-card rejection, shown to the student on /rejected and in the email. The message is
    # required for OTHER and capped at 500 characters by the API (#40); it is plain text.
    rejection_code: Mapped[RejectionCode | None] = mapped_column(enum_column(RejectionCode, 30))
    rejection_message: Mapped[str | None] = mapped_column(Text)
    rejected_at: Mapped[datetime | None]
    rejected_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    # NULL = never signed in (e.g. a staff member added by email).
    last_sign_in_at: Mapped[datetime | None]

    program: Mapped[Program | None] = relationship()
    approver: Mapped["User | None"] = relationship(
        foreign_keys="User.approved_by", remote_side="User.id"
    )
    rejecter: Mapped["User | None"] = relationship(
        foreign_keys="User.rejected_by", remote_side="User.id"
    )

    @property
    def is_staff(self) -> bool:
        """True for ``super_admin``, ``reception_admin`` and ``view_only``."""
        return self.role in STAFF_ROLES

    @property
    def is_student(self) -> bool:
        """True for the ``student`` role.

        A new, unflushed ``User`` built without ``role`` has ``None`` until the default is applied
        at flush, so ``None`` counts as ``student``.
        """
        return self.role is None or self.role == Role.STUDENT

    @validates("email")
    def _normalize_email(self, _key: str, value: str) -> str:
        """Store emails stripped and lowercase, matching ``ck_users_email_lowercase``."""
        return value.strip().lower()
