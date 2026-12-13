"""Unit tests for the bulk approve body and response schemas (``app/schemas/admin_users.py``).

#41: ``POST /admin/users/bulk-approve``.
"""

import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from app.models.system_settings import SystemSettings
from app.schemas.admin_users import (
    BULK_APPROVE_MAX_STUDENTS,
    BulkApprovedStudent,
    BulkApproveRequest,
    BulkApproveResult,
    BulkSkippedStudent,
    BulkSkipReason,
    ProposedUntilSource,
    VerifiedUntilSource,
)
from app.services.verification import (
    MANUAL_SOURCE,
    compute_verified_until,
    resolve_verified_until,
)

SEEN = "2026-12-12T10:00:15.123456+05:30"


def _student(n: int, seen: Any = SEEN) -> dict[str, Any]:
    return {"user_id": str(uuid.UUID(int=n)), "expected_id_card_uploaded_at": seen}


def test_a_minimal_body_defaults_to_no_shared_date() -> None:
    body = BulkApproveRequest.model_validate({"students": [_student(1)]})

    assert body.verified_until is None
    [entry] = body.students
    assert entry.user_id == uuid.UUID(int=1)
    assert entry.expected_id_card_uploaded_at == datetime(
        2026, 12, 12, 4, 30, 15, 123456, tzinfo=UTC
    )
    assert entry.expected_id_card_uploaded_at.utcoffset() == timedelta(hours=5, minutes=30)


@pytest.mark.parametrize("count", [1, BULK_APPROVE_MAX_STUDENTS])
def test_one_to_a_hundred_students_are_accepted(count: int) -> None:
    body = BulkApproveRequest.model_validate(
        {"students": [_student(n) for n in range(1, count + 1)], "verified_until": "2027-01-01"}
    )

    assert len(body.students) == count
    assert body.verified_until == date(2027, 1, 1)


@pytest.mark.parametrize(
    "students",
    [
        [],
        [_student(n) for n in range(1, BULK_APPROVE_MAX_STUDENTS + 2)],
        [_student(1), _student(2), _student(1)],
        [_student(1), {**_student(1), "user_id": str(uuid.UUID(int=1)).upper()}],
        [_student(1, "2026-12-12T10:00:15")],  # no UTC offset
        [_student(1, None)],
        [{"user_id": str(uuid.UUID(int=1))}],
        [{**_student(1), "verified_until": "2027-01-01"}],  # per-student date: unknown key
    ],
    ids=["empty", "101", "duplicate", "duplicate-upper-case", "naive", "null", "missing", "extra"],
)
def test_bad_student_lists_are_refused(students: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        BulkApproveRequest.model_validate({"students": students})


def test_the_duplicate_message_is_plain_words() -> None:
    with pytest.raises(ValidationError) as caught:
        BulkApproveRequest.model_validate({"students": [_student(1), _student(1)]})

    assert "List each student only once." in str(caught.value)


def test_unknown_top_level_keys_are_refused() -> None:
    with pytest.raises(ValidationError):
        BulkApproveRequest.model_validate({"students": [_student(1)], "user_ids": []})


def test_the_maximum_is_one_page() -> None:
    assert BULK_APPROVE_MAX_STUDENTS == 100


def test_the_skip_reasons_are_the_documented_four() -> None:
    assert [reason.value for reason in BulkSkipReason] == [
        "NOT_FOUND",
        "NOT_PENDING",
        "PHOTOS_CHANGED",
        "INCOMPLETE",
    ]


def test_every_source_an_approval_can_store_is_a_response_source() -> None:
    """``bulk_approve_students`` turns the stored source into ``VerifiedUntilSource``; a source
    that enum did not know would raise after the approvals were written."""
    today = date(2026, 12, 12)
    proposal = compute_verified_until(SystemSettings(id=1, verification_validity_months=6), today)
    computed = resolve_verified_until(None, proposal, today)
    typed = resolve_verified_until(date(2027, 1, 1), proposal, today)

    assert VerifiedUntilSource(computed.source) == VerifiedUntilSource.VALIDITY_MONTHS
    assert VerifiedUntilSource(typed.source) == VerifiedUntilSource.MANUAL
    assert {source.value for source in VerifiedUntilSource} == {
        *(source.value for source in ProposedUntilSource),
        MANUAL_SOURCE,
    }


def test_the_result_serialises_to_the_documented_shape() -> None:
    result = BulkApproveResult(
        approved=[
            BulkApprovedStudent(
                id=uuid.UUID(int=1),
                full_name="Aarav Patel",
                verified_until=date(2027, 6, 12),
                source=VerifiedUntilSource.VALIDITY_MONTHS,
            )
        ],
        skipped=[BulkSkippedStudent(id=uuid.UUID(int=2), reason=BulkSkipReason.NOT_PENDING)],
        approved_count=1,
    )

    assert result.model_dump(mode="json") == {
        "approved": [
            {
                "id": str(uuid.UUID(int=1)),
                "full_name": "Aarav Patel",
                "verified_until": "2027-06-12",
                "source": "validity_months",
            }
        ],
        "skipped": [{"id": str(uuid.UUID(int=2)), "reason": "NOT_PENDING"}],
        "approved_count": 1,
    }


def test_any_offset_is_kept_as_the_same_instant() -> None:
    plus_14 = datetime(2026, 12, 12, 18, 30, 15, tzinfo=timezone(timedelta(hours=14)))
    body = BulkApproveRequest.model_validate({"students": [_student(1, plus_14.isoformat())]})

    assert body.students[0].expected_id_card_uploaded_at == plus_14.astimezone(UTC)
