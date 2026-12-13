"""ID checks bodies and responses: ``/admin/users`` and bulk approve (api-design.md).

Staff-only student PII. No ID card file paths, ever: photos are reached through the
``front_photo_url`` / ``back_photo_url`` links (#36). ``verification_status`` is the *effective*
status (an ``APPROVED`` student past ``verified_until`` reads ``EXPIRED``). Built by
``app.services.admin_users``.
"""

import re
import unicodedata
import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import RejectionCode, VerificationStatus
from app.schemas.me import MeProgram, MeRejection

__all__ = [
    "BULK_APPROVE_MAX_STUDENTS",
    "REASON_MAX_LENGTH",
    "REASON_MIN_LENGTH",
    "AdminStudent",
    "AdminStudentList",
    "ApproveStudentRequest",
    "BulkApproveRequest",
    "BulkApproveResult",
    "BulkApproveStudent",
    "BulkApprovedStudent",
    "BulkSkipReason",
    "BulkSkippedStudent",
    "ProposedUntilSource",
    "RejectStudentRequest",
    "StaffRef",
    "StatusChangeRequest",
    "StudentRejection",
    "VerifiedUntilSource",
]


class _ResponseModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposedUntilSource(StrEnum):
    """Where ``proposed_verified_until`` comes from (booking-engine.md §5).

    Only ``validity_months`` (approval date + ``verification_validity_months``) since ADR-012
    removed the programme-length limit; kept as a field so the UI can say where the date is from.
    """

    VALIDITY_MONTHS = "validity_months"


class ApproveStudentRequest(_ResponseModel):
    """Body of ``PATCH /admin/users/{id}/status`` to approve (api-design.md "ID Checks").

    ``verified_until`` overrides the computed date (``null`` = approval date +
    ``verification_validity_months``, 6 by default, ADR-012);
    ``expected_status`` makes a stale click a ``409`` (the queue always sends ``"PENDING"``).
    ``expected_id_card_uploaded_at`` is the ``id_card_uploaded_at`` of the photos the approver
    looked at: if the student has sent new photos since, the approval is ``409 ID_PHOTOS_CHANGED``
    (the ID checks page always sends it; it must carry a UTC offset).
    """

    status: Literal[VerificationStatus.APPROVED]
    verified_until: date | None = None
    expected_status: VerificationStatus | None = None
    expected_id_card_uploaded_at: AwareDatetime | None = None


BULK_APPROVE_MAX_STUDENTS = 100
"""The most students one ``POST /admin/users/bulk-approve`` may name (the most on one page)."""


class BulkApproveStudent(_ResponseModel):
    """One student picked on "Approve several at once" and the photos the approver looked at.

    ``expected_id_card_uploaded_at`` is the ``id_card_uploaded_at`` shown with those photos
    (decided 12 Dec 2026: an approval is always based on the photos actually seen), so it is
    required and must carry a UTC offset.
    """

    user_id: uuid.UUID
    expected_id_card_uploaded_at: AwareDatetime


class BulkApproveRequest(_ResponseModel):
    """Body of ``POST /admin/users/bulk-approve`` (api-design.md "ID Checks"; #41).

    1-100 students, each listed once (``422 VALIDATION_ERROR`` otherwise). ``verified_until``, if
    given, is used for everyone approved and follows the single-approval range (today to 10
    years ahead); ``null`` gives each of them approval date + 6 months (ADR-012).
    """

    students: list[BulkApproveStudent] = Field(min_length=1, max_length=BULK_APPROVE_MAX_STUDENTS)
    verified_until: date | None = None

    @field_validator("students")
    @classmethod
    def _each_student_once(cls, value: list[BulkApproveStudent]) -> list[BulkApproveStudent]:
        if len({student.user_id for student in value}) != len(value):
            raise ValueError("List each student only once.")
        return value


class BulkSkipReason(StrEnum):
    """Why a student in a bulk approval was left out. Only that student is skipped."""

    # Unknown id, or not a student (staff ids are not told apart from unknown ones).
    NOT_FOUND = "NOT_FOUND"
    # No longer waiting: someone else approved or rejected them, or they were never PENDING.
    NOT_PENDING = "NOT_PENDING"
    # Photos changed (new or deleted) since the approver looked: ``id_card_uploaded_at`` differs.
    PHOTOS_CHANGED = "PHOTOS_CHANGED"
    # Details or ID photos missing (not in the waiting queue).
    INCOMPLETE = "INCOMPLETE"


class VerifiedUntilSource(StrEnum):
    """Where an approved ``verified_until`` came from (also the audit row's ``details.source``)."""

    VALIDITY_MONTHS = "validity_months"
    MANUAL = "manual"


class BulkApprovedStudent(_ResponseModel):
    """A student the bulk approval approved, with the date they can book until."""

    id: uuid.UUID
    full_name: str | None
    verified_until: date
    source: VerifiedUntilSource


class BulkSkippedStudent(_ResponseModel):
    """A student the bulk approval left as they were, and why."""

    id: uuid.UUID
    reason: BulkSkipReason


class BulkApproveResult(_ResponseModel):
    """Response of ``POST /admin/users/bulk-approve``: partial success is normal.

    Every requested id is in exactly one of ``approved`` and ``skipped``, in request order.
    """

    approved: list[BulkApprovedStudent]
    skipped: list[BulkSkippedStudent]
    approved_count: int


REASON_MIN_LENGTH = 5
REASON_MAX_LENGTH = 300


# Control characters that separate words: each run becomes one space, as the preview shows it.
_LINE_BREAKS_AND_TABS = re.compile(r"[\t\n\x0b\x0c\r\x1c-\x1f\x85]+")


def clean_reason(value: str) -> str:
    """Plain text for the student: each run of line breaks or tabs becomes one space, other
    control characters are removed, then the text is trimmed."""
    spaced = _LINE_BREAKS_AND_TABS.sub(" ", value)
    return "".join(ch for ch in spaced if unicodedata.category(ch) != "Cc").strip()


class RejectStudentRequest(_ResponseModel):
    """Body of ``PATCH /admin/users/{id}/status`` to reject an ID (api-design.md "ID Checks").

    ``reason`` is the exact text the student reads (5..300 characters after control characters
    are removed and the text is trimmed). ``reason_code`` defaults to ``OTHER``. ``reason`` may be
    left out for any code but ``OTHER``; the server then stores that code's default message.
    """

    status: Literal[VerificationStatus.REVOKED]
    reason_code: RejectionCode | None = None
    reason: str | None = None
    expected_status: VerificationStatus | None = None

    @field_validator("reason")
    @classmethod
    def _clean_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(unicodedata.category(ch) == "Cs" for ch in value):
            # A lone surrogate (a JSON "\ud800" escape) cannot be stored as UTF-8 text.
            raise ValueError("Write the message as plain text.")
        cleaned = clean_reason(value)
        if not REASON_MIN_LENGTH <= len(cleaned) <= REASON_MAX_LENGTH:
            raise ValueError(
                f"Write a message of {REASON_MIN_LENGTH} to {REASON_MAX_LENGTH} characters."
            )
        return cleaned

    @model_validator(mode="after")
    def _other_needs_a_message(self) -> Self:
        if self.reason is None and self.reason_code in (None, RejectionCode.OTHER):
            raise ValueError("Write the message the student will see.")
        return self


class StaffRef(_ResponseModel):
    """A staff member named on a student: who approved or rejected."""

    id: uuid.UUID
    full_name: str | None


StatusChangeRequest = Annotated[
    ApproveStudentRequest | RejectStudentRequest, Field(discriminator="status")
]
"""The body of ``PATCH /admin/users/{id}/status``, chosen by ``status``."""


class StudentRejection(MeRejection):
    """The ``/me`` rejection plus who rejected (staff may see it; students never do)."""

    rejected_by: StaffRef | None


class AdminStudent(_ResponseModel):
    """One student on the ID checks pages."""

    id: uuid.UUID
    email: str
    full_name: str | None
    program: MeProgram | None
    admission_year: int | None
    verification_status: VerificationStatus
    verified_until: date | None
    # ISO 8601 in IST; null until the student sent both photos.
    id_card_uploaded_at: datetime | None
    has_front_photo: bool
    has_back_photo: bool
    # Authenticated image endpoints (#36); null when that photo is not on file.
    front_photo_url: str | None
    back_photo_url: str | None
    approved_at: datetime | None
    approved_by: StaffRef | None
    # Set only while the student is REVOKED.
    rejection: StudentRejection | None
    # What approving today would store with no date typed (``compute_verified_until``).
    proposed_verified_until: date
    proposed_verified_until_source: ProposedUntilSource


class AdminStudentList(_ResponseModel):
    """A page of students plus the waiting-queue header numbers.

    ``waiting_count`` and ``oldest_waiting_since`` always describe the ``PENDING`` queue, whatever
    the filter.
    """

    items: list[AdminStudent]
    total: int
    page: int
    page_size: int
    waiting_count: int
    # ISO 8601 in IST; null when nobody waits.
    oldest_waiting_since: datetime | None
