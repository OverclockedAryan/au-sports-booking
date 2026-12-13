"""Programme schemas: ``GET /programs`` and ``/admin/programs`` (api-design.md; #34, #67).

Programmes are names only (ADR-012): no length, nothing about expiry.
"""

import unicodedata
from typing import Annotated, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, StrictBool, StrictStr, field_validator

__all__ = [
    "PROGRAM_NAME_MAX_LENGTH",
    "AdminProgram",
    "CreateProgramRequest",
    "ProgramName",
    "ProgramOut",
    "UpdateProgramRequest",
    "clean_program_name",
]

PROGRAM_NAME_MAX_LENGTH: Final = 80
"""Longest name the API accepts, after trimming (the column, ``programs.name``, is 100)."""

NAME_REQUIRED_MESSAGE: Final = "Give the programme a name."
NAME_TOO_LONG_MESSAGE: Final = (
    f"Keep the programme name to {PROGRAM_NAME_MAX_LENGTH} characters or fewer."
)
NAME_PLAIN_TEXT_MESSAGE: Final = "Write the programme name as plain text."

# Control characters (a NUL cannot even be stored) and lone surrogates (a JSON "\ud800" escape,
# which cannot be encoded as UTF-8) are refused rather than silently removed.
_REFUSED_CATEGORIES: Final = frozenset({"Cc", "Cs"})


def clean_program_name(value: str) -> str:
    """Trim ``value``; refuse an empty name, one over 80 characters or one with control characters.

    Leading and trailing whitespace (spaces, tabs, line breaks) is trimmed first; a control
    character left inside the name is refused, not removed. Raises ``ValueError`` (a
    ``422 VALIDATION_ERROR`` in a request body) with a sentence the Programmes page can show.
    Case is kept as typed; uniqueness ignores case (the service checks).
    """
    name = value.strip()
    if any(unicodedata.category(ch) in _REFUSED_CATEGORIES for ch in name):
        raise ValueError(NAME_PLAIN_TEXT_MESSAGE)
    if not name:
        raise ValueError(NAME_REQUIRED_MESSAGE)
    if len(name) > PROGRAM_NAME_MAX_LENGTH:
        raise ValueError(NAME_TOO_LONG_MESSAGE)
    return name


type ProgramName = Annotated[StrictStr, AfterValidator(clean_program_name)]
"""A programme name as typed by a Super admin: trimmed, 1-80 characters, plain text."""


class ProgramOut(BaseModel):
    """One programme in the onboarding dropdown: only what the frontend needs.

    A name only: programmes no longer carry a length (ADR-012).
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateProgramRequest(_StrictModel):
    """Body of ``POST /api/v1/admin/programs``. Any other key (e.g. ``duration_years``) is a 422."""

    name: ProgramName
    is_active: StrictBool = True


class UpdateProgramRequest(_StrictModel):
    """Body of ``PATCH /api/v1/admin/programs/{id}``: rename and/or turn on or off.

    A key left out stays as it is; an explicit ``null`` is a ``422`` (a programme always has a
    name and an on/off state).
    """

    name: ProgramName | None = None
    is_active: StrictBool | None = None

    @field_validator("name", "is_active", mode="before")
    @classmethod
    def _no_null(cls, value: object) -> object:
        # Runs only for keys that were sent, so a missing key keeps its default.
        if value is None:
            raise ValueError("Leave the field out instead of sending null.")
        return value


class AdminProgram(_StrictModel):
    """One row on the Programmes page, and the response of create and update.

    ``students_count`` is how many students have this programme on their account, whatever their
    verification status; deactivating a programme never changes it.
    """

    id: int
    name: str
    is_active: bool
    students_count: int
