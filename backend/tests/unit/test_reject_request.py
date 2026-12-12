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
