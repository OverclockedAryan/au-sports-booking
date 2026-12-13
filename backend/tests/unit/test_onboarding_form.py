"""``_int_field``: how ``POST /me/onboarding`` reads ``program_id`` and ``admission_year``."""

import pytest
from starlette.datastructures import UploadFile

from app.api.v1.me import _int_field


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("7", 7),
        ("0007", 7),
        (" 2025 ", 2025),
        ("\t2025\n", 2025),
        ("999999999", 999_999_999),  # the longest accepted: 9 digits (MAX_INT_FIELD_DIGITS)
    ],
)
def test_plain_ascii_digits_are_read(raw: str, expected: int) -> None:
    assert _int_field(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "1e3",
        "+1",
        "-1",
        "1.0",
        "1_000",
        "0x10",
        "\u0661",  # ARABIC-INDIC DIGIT ONE: isdecimal() but not ASCII
        "\uff12\uff10\uff12\uff15",  # full-width digits
        "²",  # superscript two: isdigit() but not isdecimal()
        "2025\x00",
        "1 2",
        "true",
        "1000000000",  # 10 digits: past MAX_INT_FIELD_DIGITS, never a valid id or year
        "9" * 5000,  # past Python's int-from-str digit limit: no ValueError
        "9" * 20,
    ],
)
def test_anything_else_is_none(raw: str) -> None:
    assert _int_field(raw) is None


@pytest.mark.parametrize("value", [None, 7, True, ["7"], b"7"])
def test_non_strings_are_none(value: object) -> None:
    assert _int_field(value) is None


def test_an_uploaded_file_is_none() -> None:
    assert _int_field(UploadFile(file=None, filename="7")) is None  # type: ignore[arg-type]
