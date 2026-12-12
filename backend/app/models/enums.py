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


class EmailTemplate(StrEnum):
    """``email_outbox.template``: the only four emails students get (business-rules.md Rule 7)."""

    VERIFICATION_APPROVED = "VERIFICATION_APPROVED"
    # Any change to REVOKED, including an ID-card rejection; carries the reason.
    VERIFICATION_REVOKED = "VERIFICATION_REVOKED"
    VERIFICATION_EXPIRING = "VERIFICATION_EXPIRING"
    # Staff cancel, block preemption, sport/court closure, revocation, ID-photo deletion and a
    # shortened verified_until; carries the booking's cancellation_reason.
    BOOKING_CANCELLED_BY_ADMIN = "BOOKING_CANCELLED_BY_ADMIN"


class EmailStatus(StrEnum):
    """``email_outbox.status``: the worker moves ``PENDING`` rows to ``SENT`` or ``FAILED``."""

    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"


class AuditAction(StrEnum):
    """``audit_logs.action_type``: one value per kind of staff mutation (logging.md).

    Unlike the enums above it is stored as plain ``VARCHAR`` with no ``CHECK``, so adding an
    action needs no migration. Never rename or remove a value: audit rows are immutable and keep
    the old one.
    """

    ID_APPROVED = "ID_APPROVED"
    ID_BULK_APPROVED = "ID_BULK_APPROVED"
    # Any change to REVOKED (an ID-card rejection or a later revocation), with the reason.
    ID_REJECTED = "ID_REJECTED"
    # Programme / admission year correction, or verified_until set or extended.
    VERIFICATION_UPDATED = "VERIFICATION_UPDATED"
    ID_PHOTOS_DELETED = "ID_PHOTOS_DELETED"
    BOOKING_NO_SHOW = "BOOKING_NO_SHOW"
    BOOKING_NO_SHOW_UNDONE = "BOOKING_NO_SHOW_UNDONE"
    BOOKING_CANCELLED_BY_STAFF = "BOOKING_CANCELLED_BY_STAFF"
    BOOKING_MANUAL_CREATED = "BOOKING_MANUAL_CREATED"
    BLOCK_CREATED = "BLOCK_CREATED"
    BLOCK_UPDATED = "BLOCK_UPDATED"
    BLOCK_DELETED = "BLOCK_DELETED"
    SETTINGS_UPDATED = "SETTINGS_UPDATED"
    SPORT_CREATED = "SPORT_CREATED"
    SPORT_UPDATED = "SPORT_UPDATED"
    VENUE_CREATED = "VENUE_CREATED"
    # Includes capacity changes and opening or closing a court.
    VENUE_UPDATED = "VENUE_UPDATED"
    PROGRAM_CREATED = "PROGRAM_CREATED"
    PROGRAM_UPDATED = "PROGRAM_UPDATED"
    STAFF_ADDED = "STAFF_ADDED"
    STAFF_ROLE_CHANGED = "STAFF_ROLE_CHANGED"
    STAFF_REMOVED = "STAFF_REMOVED"


class AuditTarget(StrEnum):
    """``audit_logs.target_type``: what ``target_id`` points at (``VARCHAR``, no ``CHECK``)."""

    USER = "user"
    BOOKING = "booking"
    ADMIN_BLOCK = "admin_block"
    # A whole recurring series: target_id is its recurrence_group_id.
    BLOCK_SERIES = "block_series"
    # The singleton row: target_id is "1".
    SYSTEM_SETTINGS = "system_settings"
    SPORT = "sport"
    VENUE = "venue"
    PROGRAM = "program"
