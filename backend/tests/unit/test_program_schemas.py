"""Programme request and response schemas (#67): names only, trimmed, plain text, 1-80."""

from typing import Any

import pytest
from pydantic import ValidationError

from app.schemas.programs import (
    PROGRAM_NAME_MAX_LENGTH,
    AdminProgram,
    CreateProgramRequest,
    UpdateProgramRequest,
    clean_program_name,
)
from app.services.programs import duplicate_name_message


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("BTech", "BTech"),
        ("  BTech  ", "BTech"),
        ("\tB.Tech\n", "B.Tech"),
        ("\u00a0IMBA\u2003", "IMBA"),  # no-break and em spaces are whitespace too
        ("Life  Sciences", "Life  Sciences"),  # inner spaces are kept as typed
        ("btech", "btech"),  # case is kept; uniqueness ignores it
        ("Integrated M.Sc. (Life Sciences)", "Integrated M.Sc. (Life Sciences)"),
        ("x" * PROGRAM_NAME_MAX_LENGTH, "x" * PROGRAM_NAME_MAX_LENGTH),
        (" " + "x" * PROGRAM_NAME_MAX_LENGTH + " ", "x" * PROGRAM_NAME_MAX_LENGTH),
        ("Bé", "Bé"),
    ],
)
def test_clean_program_name_trims_and_keeps_the_rest(raw: str, clean: str) -> None:
    assert clean_program_name(raw) == clean


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("", "Give the programme a name."),
        ("   ", "Give the programme a name."),
        ("\n\t", "Give the programme a name."),
        ("x" * (PROGRAM_NAME_MAX_LENGTH + 1), "Keep the programme name to 80 characters or fewer."),
        ("B\x00Tech", "Write the programme name as plain text."),
        ("B\x7fTech", "Write the programme name as plain text."),
        ("B\nTech", "Write the programme name as plain text."),
        ("B\ud800Tech", "Write the programme name as plain text."),
    ],
)
def test_clean_program_name_refuses_empty_long_or_control_text(raw: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        clean_program_name(raw)


def test_the_limit_is_80_and_fits_the_column() -> None:
    assert PROGRAM_NAME_MAX_LENGTH == 80
    assert PROGRAM_NAME_MAX_LENGTH <= 100  # programs.name is VARCHAR(100)


def test_create_defaults_to_active_and_trims() -> None:
    body = CreateProgramRequest.model_validate({"name": " BDes "})

    assert (body.name, body.is_active) == ("BDes", True)


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"name": None},
        {"name": 5},
        {"name": "BDes", "is_active": "true"},
        {"name": "BDes", "is_active": 1},
        {"name": "BDes", "duration_years": 4},
    ],
)
def test_create_refuses_missing_coerced_or_unknown_fields(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CreateProgramRequest.model_validate(data)


def test_update_keeps_left_out_fields_as_none() -> None:
    assert UpdateProgramRequest.model_validate({}).model_dump() == {
        "name": None,
        "is_active": None,
    }
    assert UpdateProgramRequest.model_validate({"is_active": False}).model_dump() == {
        "name": None,
        "is_active": False,
    }
    assert UpdateProgramRequest.model_validate({"name": "  BA "}).name == "BA"


@pytest.mark.parametrize("data", [{"name": None}, {"is_active": None}, {"id": 1}])
def test_update_refuses_explicit_nulls_and_unknown_fields(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        UpdateProgramRequest.model_validate(data)


def test_the_admin_item_has_exactly_the_documented_keys() -> None:
    assert set(AdminProgram.model_fields) == {"id", "name", "is_active", "students_count"}


def test_the_duplicate_message_names_the_programme_already_using_the_name() -> None:
    assert duplicate_name_message("BTech") == (
        'There is already a programme called "BTech". Pick a different name.'
    )
