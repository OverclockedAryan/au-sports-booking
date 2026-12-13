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
    program_name_key,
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


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        # Zero-width spaces and joiners, word joiner, BOM, soft hyphen and blank letters (Hangul
        # filler) at either end draw nothing, so they are trimmed like spaces.
        ("\u200bBTech\ufeff", "BTech"),
        ("\u2060 BTech \u200d", "BTech"),
        ("\u00adIMBA\u3164", "IMBA"),
        ("\u200e BDes \u200f", "BDes"),  # left-to-right / right-to-left marks
        # Joiners inside the name are kept: Gujarati, Hindi and emoji need them.
        ("\u0a95\u0acd\u200d\u0ab7 Studies", "\u0a95\u0acd\u200d\u0ab7 Studies"),
        ("Design \U0001f469\u200d\U0001f4bb", "Design \U0001f469\u200d\U0001f4bb"),
        # Stored composed (NFC): "e" + combining acute is the same name as "\u00e9".
        ("Cafe\u0301 Studies", "Caf\u00e9 Studies"),
        # The 80-character limit counts the composed name.
        ("e\u0301" * PROGRAM_NAME_MAX_LENGTH, "\u00e9" * PROGRAM_NAME_MAX_LENGTH),
    ],
)
def test_clean_program_name_trims_invisible_edges_and_composes(raw: str, clean: str) -> None:
    assert clean_program_name(raw) == clean


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("\u200b", "Give the programme a name."),
        ("\u200b\u200c\u3164\ufeff", "Give the programme a name."),
        (" \u2800 ", "Give the programme a name."),  # braille blank
        # Direction controls can make the name display backwards (spoofing in the sign-up list
        # and the Activity log); a programme name never needs them.
        ("\u202eBTech", "Write the programme name as plain text."),
        ("B\u202aTech", "Write the programme name as plain text."),
        ("B\u2066Tech\u2069", "Write the programme name as plain text."),
    ],
)
def test_clean_program_name_refuses_invisible_or_reordered_names(raw: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        clean_program_name(raw)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("BTech", "btech"),
        ("BTech", "BTECH"),
        ("BTech", "\uff22\uff34\uff45\uff43\uff48"),  # fullwidth
        ("B Tech", "B\u00a0tech"),  # no-break space
        ("B Tech", "B \u3000 Tech"),  # spaces of any kind and number count as one
        ("BTech", "B\u200b\u200cTe\u2060ch"),  # invisible characters are left out
        ("BTech", "BT\u3164ech"),  # a blank letter too
        ("Fine Arts", "\ufb01ne arts"),
        ("MSc II", "msc \u2161"),
        ("Stra\u00dfe", "STRASSE"),
        ("Caf\u00e9", "CAFE\u0301"),
        ("\u0391\u03b8\u03ae\u03bd\u03b1", "\u03b1\u03b8\u03b7\u0301\u03bd\u03b1"),  # Greek
        ("B\u0130o", "bi\u0307o"),
    ],
)
def test_program_name_key_matches_names_a_page_would_show_the_same(a: str, b: str) -> None:
    assert program_name_key(a) == program_name_key(b)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("BTech", "B.Tech"),
        ("BTech", "B Tech"),  # a space where there was none is a different name
        ("Bio", "B\u0130o"),  # dotted capital I
        ("Bio", "B\u0131o"),  # dotless small i
        ("Cafe", "Caf\u00e9"),
        ("B_ech", "BTech"),  # no wildcards
        ("BTech", "\u0412Tech"),  # Cyrillic Ve: look-alike letters are not folded
    ],
)
def test_program_name_key_keeps_different_letters_apart(a: str, b: str) -> None:
    assert program_name_key(a) != program_name_key(b)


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
