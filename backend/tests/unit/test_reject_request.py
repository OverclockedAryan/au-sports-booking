"""The reject body of ``PATCH /admin/users/{id}/status`` (#40): validation and body choice."""

import pytest
from pydantic import TypeAdapter, ValidationError

from app.models.enums import RejectionCode
from app.schemas.admin_users import (
    ApproveStudentRequest,
    RejectStudentRequest,
    StatusChangeRequest,
    clean_reason,
)

ADAPTER: TypeAdapter[ApproveStudentRequest | RejectStudentRequest] = TypeAdapter(
    StatusChangeRequest
)


def test_the_status_picks_the_body() -> None:
    assert isinstance(ADAPTER.validate_python({"status": "APPROVED"}), ApproveStudentRequest)
    assert isinstance(
        ADAPTER.validate_python({"status": "REVOKED", "reason": "Retake the photo."}),
        RejectStudentRequest,
    )


def test_other_statuses_are_refused() -> None:
    with pytest.raises(ValidationError):
        ADAPTER.validate_python({"status": "PENDING", "reason": "Retake the photo."})


def test_the_reason_is_trimmed_and_control_characters_are_removed() -> None:
    body = RejectStudentRequest.model_validate(
        {"status": "REVOKED", "reason": "  Retake\x00 it.\n"}
    )
    assert body.reason == "Retake it."
    assert body.reason_code is None


@pytest.mark.parametrize("reason", ["", "    ", "abcd", "x" * 301, "\x00\x01 ab \x02"])
def test_a_reason_must_be_5_to_300_characters_after_cleaning(reason: str) -> None:
    with pytest.raises(ValidationError):
        RejectStudentRequest.model_validate({"status": "REVOKED", "reason": reason})


@pytest.mark.parametrize("code", [None, RejectionCode.OTHER])
def test_other_needs_a_reason(code: RejectionCode | None) -> None:
    with pytest.raises(ValidationError):
        RejectStudentRequest.model_validate({"status": "REVOKED", "reason_code": code})


def test_a_named_code_may_leave_the_reason_out() -> None:
    body = RejectStudentRequest.model_validate(
        {"status": "REVOKED", "reason_code": "PHOTO_UNCLEAR"}
    )
    assert body.reason is None


def test_unknown_codes_and_extra_keys_are_refused() -> None:
    with pytest.raises(ValidationError):
        RejectStudentRequest.model_validate(
            {"status": "REVOKED", "reason_code": "BLURRY_PHOTO", "reason": "Retake the photo."}
        )
    with pytest.raises(ValidationError):
        RejectStudentRequest.model_validate(
            {"status": "REVOKED", "reason": "Retake the photo.", "extra": 1}
        )


def test_clean_reason_keeps_html_as_text() -> None:
    assert clean_reason(" <b>hi</b> ") == "<b>hi</b>"


@pytest.mark.parametrize("reason", ["Retake \ud800 it.", "\udfffRetake it.", "Retake it.\udc00"])
def test_a_lone_surrogate_is_refused(reason: str) -> None:
    with pytest.raises(ValidationError):
        RejectStudentRequest.model_validate({"status": "REVOKED", "reason": reason})


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    [
        ("blurry.\nRetake", "blurry. Retake"),
        ("one\r\n\r\ntwo", "one two"),
        ("a\tb\x0bc\x0cd\x1ce\x85f", "a b c d e f"),
        ("keep \n spaces", "keep   spaces"),
        ("nul\x00gone\x07", "nulgone"),
        ("\n\t padded \r\n", "padded"),
    ],
)
def test_clean_reason_turns_line_breaks_and_tabs_into_one_space(raw: str, cleaned: str) -> None:
    assert clean_reason(raw) == cleaned


# --- Invisible characters (decision of 13 Dec 2026) -------------------------------------------
# A reason the student cannot see is no reason: zero-width and other invisible characters do not
# count towards the 5-character minimum, direction controls are removed, and the joiners that
# Indian scripts and emoji need are kept inside the text.


@pytest.mark.parametrize(
    "reason",
    [
        "\u200b\u200c\u200d\u2060\u202e",  # zero-width space/non-joiner/joiner, word joiner, RLO
        "\u200b" * 10,
        "\ufeff\u00ad\u180e\u2061\u2064",  # BOM, soft hyphen, other format characters
        "\u200b     \u200b",  # spaces wrapped in zero-width spaces
        "\u3164\u3164\u3164\u3164\u3164",  # Hangul filler: a letter that draws nothing
        "\u115f\u1160\uffa0\u2800\u034f",  # more blank letters, braille blank, CGJ
        "ab\u200b\u200b\u200bc",  # 3 characters padded to 6
        "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069",  # direction controls only
    ],
)
def test_invisible_characters_do_not_count_towards_the_minimum(reason: str) -> None:
    with pytest.raises(ValidationError):
        RejectStudentRequest.model_validate({"status": "REVOKED", "reason": reason})


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    [
        ("Retake \u202ethe photo\u202c please", "Retake the photo please"),
        ("\u2066Retake\u2069 \u202a\u202b\u202d it\u2067\u2068.", "Retake  it."),
        ("\u200b\ufeff Retake it. \u2060\u3164", "Retake it."),
    ],
)
def test_direction_controls_go_and_invisible_ends_are_trimmed(raw: str, cleaned: str) -> None:
    assert clean_reason(raw) == cleaned


@pytest.mark.parametrize(
    "reason",
    [
        "क्\u200dष photo is blurry",  # Hindi half-form with a zero-width joiner
        "ફોટો\u200c ઝાંખો છે",  # Gujarati with a zero-width non-joiner
        "Not an ID card 👨\u200d👩\u200d👧",  # an emoji sequence glued by joiners
    ],
)
def test_joiners_inside_real_text_are_kept(reason: str) -> None:
    body = RejectStudentRequest.model_validate({"status": "REVOKED", "reason": reason})
    assert body.reason == reason


def test_a_short_word_in_another_script_still_counts() -> None:
    # 5 visible Gujarati characters plus a joiner: enough.
    body = RejectStudentRequest.model_validate({"status": "REVOKED", "reason": "ફોટો\u200cખ"})
    assert body.reason == "ફોટો\u200cખ"
