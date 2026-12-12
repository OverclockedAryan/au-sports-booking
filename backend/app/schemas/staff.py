"""Staff & roles request and response schemas (``/api/v1/admin/staff``, api-design.md)."""

import re
import uuid
from datetime import datetime
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from app.models.enums import Role
from app.models.user import normalize_email

__all__ = [
    "AddStaffRequest",
    "StaffList",
    "StaffMember",
    "StaffRole",
    "UpdateStaffRequest",
]

type StaffRole = Literal[Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY]

_EMAIL_MAX_LENGTH: Final = 320
_LOCAL_PART_MAX_LENGTH: Final = 64
_DOMAIN_MAX_LENGTH: Final = 253
_LOCAL_PART_RE: Final = re.compile(r"^[a-z0-9.!#$%&'*+/=?^_`{|}~-]+$")
_DOMAIN_LABEL_RE: Final = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_TLD_RE: Final = re.compile(r"^[a-z]{2,63}$")
_INVALID_EMAIL_MESSAGE: Final = "Enter a valid email address."


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _validate_email_syntax(value: str) -> str:
    """Trim, lowercase, and check basic email structure (domain check is in the service)."""
    normalized = normalize_email(value)
    if (
        not normalized
        or len(normalized) > _EMAIL_MAX_LENGTH
        or normalized.count("@") != 1
        or any(ch.isspace() for ch in normalized)
    ):
        raise ValueError(_INVALID_EMAIL_MESSAGE)
    local, _, domain = normalized.partition("@")
    if (
        not local
        or len(local) > _LOCAL_PART_MAX_LENGTH
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
        or not _LOCAL_PART_RE.fullmatch(local)
    ):
        raise ValueError(_INVALID_EMAIL_MESSAGE)
    labels = domain.split(".")
    if (
        len(domain) > _DOMAIN_MAX_LENGTH
        or len(labels) < 2
        or any(not _DOMAIN_LABEL_RE.fullmatch(label) for label in labels)
        or not _TLD_RE.fullmatch(labels[-1])
    ):
        raise ValueError(_INVALID_EMAIL_MESSAGE)
    return normalized


class AddStaffRequest(_StrictModel):
    """Body of ``POST /api/v1/admin/staff``; role defaults to least privilege (``view_only``)."""

    email: str
    role: StaffRole = Role.VIEW_ONLY

    @field_validator("email")
    @classmethod
    def _clean_email(cls, value: str) -> str:
        return _validate_email_syntax(value)


class UpdateStaffRequest(_StrictModel):
    """Body of ``PATCH /api/v1/admin/staff/{id}`` (staff roles only; removing uses DELETE)."""

    role: StaffRole


class StaffMember(_StrictModel):
    """One row of the Staff & roles table and the response from add / role-change."""

    id: uuid.UUID
    email: str
    full_name: str | None
    role: StaffRole
    last_sign_in_at: datetime | None
    created_at: datetime
    pending_first_sign_in: bool
    is_self: bool
    is_last_super_admin: bool


class StaffList(_StrictModel):
    """Response wrapper of ``GET /api/v1/admin/staff``."""

    items: list[StaffMember]
