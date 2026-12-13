"""Programme schemas: ``GET /programs`` and ``/admin/programs`` (api-design.md; #34, #67).

Programmes are names only (ADR-012): no length, nothing about expiry.
"""

import unicodedata
from typing import Annotated, Final

from pydantic import AfterValidator, BaseModel, ConfigDict, StrictBool, StrictStr, field_validator

from app.schemas.admin_users import BLANK_CHARACTERS

__all__ = [
    "PROGRAM_NAME_MAX_LENGTH",
    "AdminProgram",
    "CreateProgramRequest",
    "ProgramName",
    "ProgramOut",
    "UpdateProgramRequest",
    "clean_program_name",
    "program_name_key",
]

PROGRAM_NAME_MAX_LENGTH: Final = 80
"""Longest name the API accepts, after trimming (the column, ``programs.name``, is 100)."""

NAME_REQUIRED_MESSAGE: Final = "Give the programme a name."
NAME_TOO_LONG_MESSAGE: Final = (
    f"Keep the programme name to {PROGRAM_NAME_MAX_LENGTH} characters or fewer."
)
NAME_PLAIN_TEXT_MESSAGE: Final = "Write the programme name as plain text."

# Direction controls (embeddings, overrides, isolates) can make a name display backwards in the
# sign-up list and the Activity log; a programme name never needs them, so they are refused.
_DIRECTION_CONTROLS: Final = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def _is_invisible(ch: str) -> bool:
    """A character that draws nothing: a format character (category ``Cf``: zero-width spaces and
    joiners, BOM, soft hyphen, direction marks) or a blank letter (Hangul filler, braille blank).
    """
    return unicodedata.category(ch) == "Cf" or ch in BLANK_CHARACTERS


def _trim(text: str) -> str:
    """``text`` without spaces or invisible characters at either end (joiners inside are kept)."""
    start, end = 0, len(text)
    while start < end and (text[start].isspace() or _is_invisible(text[start])):
        start += 1
    while end > start and (text[end - 1].isspace() or _is_invisible(text[end - 1])):
        end -= 1
    return text[start:end]


def clean_program_name(value: str) -> str:
    """Compose, trim and check ``value``: 1-80 characters of plain text.

    Lone surrogates (a JSON ``"\\ud800"`` escape, which cannot be stored as UTF-8) and direction
    controls are refused anywhere. The name is then composed (Unicode NFC, so ``"e"`` + combining
    acute is stored as ``"\u00e9"``) and spaces and invisible characters (zero-width characters,
    BOM, soft hyphen, blank letters) are trimmed from both ends; joiners inside are kept, as
    Gujarati, Hindi and emoji need them. A control character left inside (a NUL cannot even be
    stored) is refused, not removed. Raises ``ValueError`` (a ``422 VALIDATION_ERROR`` in a
    request body) with a sentence the Programmes page can show. Case is kept as typed;
    uniqueness compares ``program_name_key`` (the service checks).
    """
    if any(unicodedata.category(ch) == "Cs" or ch in _DIRECTION_CONTROLS for ch in value):
        raise ValueError(NAME_PLAIN_TEXT_MESSAGE)
    name = _trim(unicodedata.normalize("NFC", value))
    if any(unicodedata.category(ch) == "Cc" for ch in name):
        raise ValueError(NAME_PLAIN_TEXT_MESSAGE)
    if not name:
        raise ValueError(NAME_REQUIRED_MESSAGE)
    if len(name) > PROGRAM_NAME_MAX_LENGTH:
        raise ValueError(NAME_TOO_LONG_MESSAGE)
    return name


def program_name_key(name: str) -> str:
    """What two programme names are compared by: equal keys = the same name (``409``).

    Unicode compatibility forms are folded (NFKC: fullwidth letters, ligatures, no-break and other
    spaces, Roman numerals), then case (full case folding: ``"Stra\u00dfe"`` = ``"STRASSE"``,
    and ``"\u0130"`` folds to ``"i"`` + combining dot, so dotted and dotless i stay different
    letters), invisible characters are left out and every run of spaces counts as one (a page
    shows them the same). Computed in Python, so it never depends on the database locale.
    """
    folded = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", name).casefold())
    return " ".join("".join(ch for ch in folded if not _is_invisible(ch)).split())


type ProgramName = Annotated[StrictStr, AfterValidator(clean_program_name)]
"""A programme name as typed by a Super admin: composed, trimmed, 1-80 characters, plain text."""


class ProgramOut(BaseModel):
    """One programme in the onboarding dropdown: a name to pick (no length, ADR-012)."""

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
