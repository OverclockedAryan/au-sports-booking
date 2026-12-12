"""String enums shared by models, schemas and ``app/auth/permissions.py``.

Each is stored as ``VARCHAR`` plus a named ``CHECK`` listing the same values (no native PostgreSQL
``ENUM``). Values must equal the ``CHECK`` lists in the migrations and the unions in
``frontend/src/lib/api/types.ts``; parity tests enforce both. Map a column with
``app.db.base.enum_column()``.
"""

from enum import StrEnum


class Role(StrEnum):
    """``users.role``: one student role and three fixed staff roles (ADR-009)."""

    STUDENT = "student"
    SUPER_ADMIN = "super_admin"
    RECEPTION_ADMIN = "reception_admin"
    VIEW_ONLY = "view_only"


STAFF_ROLES: frozenset[Role] = frozenset({Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY})


class VerificationStatus(StrEnum):
    """``users.verification_status``; staff rows are always ``APPROVED``."""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REVOKED = "REVOKED"
    EXPIRED = "EXPIRED"


class RejectionCode(StrEnum):
    """``users.rejection_code``: the five ID-card reject reasons (business-rules.md Rule 5)."""

    PHOTO_UNCLEAR = "PHOTO_UNCLEAR"
    NOT_AU_ID = "NOT_AU_ID"
    NAME_MISMATCH = "NAME_MISMATCH"
    PROGRAM_YEAR_MISMATCH = "PROGRAM_YEAR_MISMATCH"
    OTHER = "OTHER"


class BookingStatus(StrEnum):
    """``bookings.status``: a player's spot is confirmed, cancelled, or marked as a no-show."""

    CONFIRMED = "CONFIRMED"
    CANCELLED_BY_USER = "CANCELLED_BY_USER"
    CANCELLED_BY_ADMIN = "CANCELLED_BY_ADMIN"
    NO_SHOW = "NO_SHOW"


class QuotaScope(StrEnum):
    """``system_settings.quota_scope``: whether the daily quota counts per sport or per court."""

    PER_SPORT = "per_sport"
    PER_COURT = "per_court"
