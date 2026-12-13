"""The verification state machine, effective status and booking guard, without a database (#37)."""

from datetime import date
from typing import Any

import pytest

from app.core.errors import ApiError, ErrorCode
from app.core.time import now_utc
from app.models import User
from app.models.enums import RejectionCode, Role, VerificationStatus
from app.models.system_settings import SystemSettings
from app.schemas.admin_users import ProposedUntilSource
from app.services import verification
from app.services.verification import (
    DEFAULT_REJECTION_MESSAGES,
    TRANSITIONS,
    VerifiedUntilProposal,
    add_months,
    assert_can_book,
    assert_transition,
    assert_verified_student,
    compute_verified_until,
    effective_status,
    is_allowed_transition,
    onboarding_complete,
    rejection_message,
    resolve_verified_until,
)
from app.storage.id_cards import new_relative_path

P = VerificationStatus.PENDING
A = VerificationStatus.APPROVED
R = VerificationStatus.REVOKED
E = VerificationStatus.EXPIRED

TODAY = date(2027, 6, 30)

# The issue's table, row by row (the (new) -> PENDING insert and the unchanged-status photo
# deletions are not transitions).
ALLOWED = [
    (P, P),  # re-send details and photos
    (P, A),  # approve
    (P, R),  # reject
    (A, A),  # correct programme/year, change verified_until
    (A, R),  # revoke
    (E, R),  # revoke
    (A, E),  # nightly sweep, or verified_until shortened into the past
    (R, P),  # re-upload
    (E, P),  # re-upload
    (R, A),  # re-approve
    (E, A),  # approve or extend
    (A, P),  # ID photos deleted, or a staff member removed
]
FORBIDDEN = [
    (P, E),
    (R, R),
    (E, E),
    (R, E),
]


def _student(**fields: Any) -> User:
    values: dict[str, Any] = {
        "email": "aarav@ahduni.edu.in",
        "role": Role.STUDENT,
        "verification_status": A,
        "verified_until": date(2027, 6, 30),
        "program_id": 1,
        "admission_year": 2024,
        "id_card_consent_at": now_utc(),
        "id_card_front_path": new_relative_path(),
        "id_card_back_path": new_relative_path(),
    }
    values.update(fields)
    return User(**values)


@pytest.mark.parametrize(("current", "target"), ALLOWED)
def test_every_allowed_transition_passes(
    current: VerificationStatus, target: VerificationStatus
) -> None:
    assert_transition(current, target)
    assert is_allowed_transition(current, target)


@pytest.mark.parametrize(("current", "target"), FORBIDDEN)
def test_forbidden_transitions_are_409(
    current: VerificationStatus, target: VerificationStatus
) -> None:
    with pytest.raises(ApiError) as caught:
        assert_transition(current, target)

    assert caught.value.status_code == 409
    assert caught.value.error_code == ErrorCode.INVALID_STATUS_TRANSITION
    assert caught.value.message == "This student's status has just changed. Please refresh."


def test_the_table_is_exactly_the_allowed_list() -> None:
    assert {(c, t) for c, targets in TRANSITIONS.items() for t in targets} == set(ALLOWED)
    assert set(TRANSITIONS) == set(VerificationStatus)
    assert not set(ALLOWED) & set(FORBIDDEN)


# --- effective_status -----------------------------------------------------------------------


def test_approved_is_still_approved_on_the_last_day() -> None:
    user = _student(verified_until=TODAY)

    assert effective_status(user, TODAY) == A


def test_approved_is_expired_the_day_after_verified_until() -> None:
    user = _student(verified_until=date(2027, 6, 29))

    assert effective_status(user, TODAY) == E
    # The stored value is untouched: only the nightly job writes EXPIRED.
    assert user.verification_status == A


@pytest.mark.parametrize("status", [P, R, E])
def test_other_statuses_are_reported_as_stored(status: VerificationStatus) -> None:
    user = _student(verification_status=status, verified_until=date(2020, 1, 1))

    assert effective_status(user, TODAY) == status


def test_staff_never_expire() -> None:
    user = User(email="s@ahduni.edu.in", role=Role.RECEPTION_ADMIN, verification_status=A)

    assert effective_status(user, TODAY) == A


def test_the_default_day_is_today_in_ist() -> None:
    assert effective_status(_student(verified_until=date(2000, 1, 1))) == E
    assert effective_status(_student(verified_until=date(2999, 1, 1))) == A


# --- onboarding_complete --------------------------------------------------------------------


@pytest.mark.parametrize(
    "missing",
    [
        "program_id",
        "admission_year",
        "id_card_consent_at",
        "id_card_front_path",
        "id_card_back_path",
    ],
)
def test_onboarding_needs_all_five_fields(missing: str) -> None:
    assert onboarding_complete(_student()) is True
    assert onboarding_complete(_student(**{missing: None})) is False


def test_staff_are_always_complete() -> None:
    assert onboarding_complete(User(email="s@ahduni.edu.in", role=Role.VIEW_ONLY)) is True


# --- the booking guard ----------------------------------------------------------------------


def _refused(user: User, booking_date: date | None = None) -> ApiError:
    with pytest.raises(ApiError) as caught:
        if booking_date is None:
            assert_verified_student(user, TODAY)
        else:
            assert_can_book(user, booking_date, TODAY)
    assert caught.value.status_code == 403
    assert caught.value.error_code == ErrorCode.ACCOUNT_UNVERIFIED
    return caught.value


def test_an_approved_complete_student_may_book_up_to_verified_until() -> None:
    user = _student(verified_until=date(2027, 7, 15))

    assert_verified_student(user, TODAY)
    assert_can_book(user, TODAY, TODAY)
    assert_can_book(user, date(2027, 7, 15), TODAY)


def test_booking_after_verified_until_is_refused() -> None:
    error = _refused(_student(verified_until=date(2027, 7, 15)), date(2027, 7, 16))

    assert error.message == "Your access ends on 15 July 2027, so you can't book after that."


@pytest.mark.parametrize("status", [P, R])
def test_pending_and_revoked_students_are_refused(status: VerificationStatus) -> None:
    user = _student(verification_status=status, verified_until=None)

    assert _refused(user).message == "Your ID check isn't approved yet."
    assert _refused(user, TODAY).message == "Your ID check isn't approved yet."


@pytest.mark.parametrize(
    ("status", "verified_until", "message"),
    [
        (E, date(2027, 6, 30), "Your access ended on 30 June 2027."),
        # Approved in the database, but the nightly job has not run yet.
        (A, date(2027, 6, 29), "Your access ended on 29 June 2027."),
        (E, date(2027, 1, 5), "Your access ended on 5 January 2027."),
    ],
)
def test_an_expired_student_is_told_when_access_ended(
    status: VerificationStatus, verified_until: date, message: str
) -> None:
    user = _student(verification_status=status, verified_until=verified_until)

    assert _refused(user).message == message
    assert _refused(user, TODAY).message == message


def test_an_expired_student_without_a_date_gets_the_generic_message() -> None:
    user = _student(verification_status=E, verified_until=None)

    assert _refused(user, TODAY).message == "Your ID check isn't approved yet."


@pytest.mark.parametrize(
    "missing",
    ["program_id", "admission_year", "id_card_consent_at", "id_card_front_path"],
)
def test_an_incomplete_student_is_refused(missing: str) -> None:
    user = _student(**{missing: None})

    assert _refused(user, TODAY).message == "Your ID check isn't approved yet."


def test_staff_cannot_be_booked_for() -> None:
    user = User(email="s@ahduni.edu.in", role=Role.SUPER_ADMIN, verification_status=A)

    _refused(user, TODAY)


# --- rejection_message ----------------------------------------------------------------------


def test_the_stored_message_is_shown_exactly() -> None:
    user = _student(
        verification_status=R,
        rejection_code=RejectionCode.OTHER,
        rejection_message="<b>Resend</b> both sides",
        rejected_at=now_utc(),
    )

    assert rejection_message(user) == "<b>Resend</b> both sides"


@pytest.mark.parametrize("code", list(RejectionCode))
def test_a_default_message_exists_for_every_reason(code: RejectionCode) -> None:
    user = _student(verification_status=R, rejection_code=code, rejection_message=None)

    assert rejection_message(user) == DEFAULT_REJECTION_MESSAGES[code]
    assert rejection_message(user)


# compute_verified_until / resolve_verified_until (#39; ADR-012 / #148: validity months only) ----

OUT_OF_RANGE = "Pick an expiry date from today to 10 years ahead."


def _settings(months: int) -> SystemSettings:
    return SystemSettings(id=1, verification_validity_months=months)


@pytest.mark.parametrize(
    ("today", "months", "expected"),
    [
        (date(2026, 12, 12), 6, date(2027, 6, 12)),
        (date(2026, 8, 31), 6, date(2027, 2, 28)),  # end-of-month clamp (#148 acceptance)
        (date(2027, 8, 31), 6, date(2028, 2, 29)),  # ... into a leap February
        (date(2027, 8, 30), 6, date(2028, 2, 29)),
        (date(2026, 9, 1), 6, date(2027, 3, 1)),  # never rolls over into March
        (date(2026, 1, 31), 1, date(2026, 2, 28)),
        (date(2028, 1, 31), 1, date(2028, 2, 29)),
        (date(2028, 2, 29), 12, date(2029, 2, 28)),  # leap day, non-leap target
        (date(2028, 2, 29), 6, date(2028, 8, 29)),
        (date(2026, 12, 31), 2, date(2027, 2, 28)),  # crosses the year
        (date(2026, 3, 31), 6, date(2026, 9, 30)),  # 31 -> 30-day month
        (date(2026, 12, 12), 1, date(2027, 1, 12)),  # smallest allowed period
        (date(2026, 12, 12), 60, date(2031, 12, 12)),  # largest allowed period
        (date(2028, 2, 29), 60, date(2033, 2, 28)),
        (date(2026, 12, 31), 60, date(2031, 12, 31)),
    ],
)
def test_compute_verified_until_adds_calendar_months(
    today: date, months: int, expected: date
) -> None:
    proposal = compute_verified_until(_settings(months), today)

    assert proposal == (expected, ProposedUntilSource.VALIDITY_MONTHS)
    assert proposal.verified_until == expected
    assert proposal.source is ProposedUntilSource.VALIDITY_MONTHS


def test_the_proposal_only_has_a_date_and_a_source() -> None:
    """The "no rule configured" reason is gone with the nullable setting (#148)."""
    assert VerifiedUntilProposal._fields == ("verified_until", "source")


def test_the_only_proposal_source_is_the_validity_period() -> None:
    assert [source.value for source in ProposedUntilSource] == ["validity_months"]


def test_the_out_of_range_message_names_both_ends() -> None:
    assert verification.EXPIRY_OUT_OF_RANGE_MESSAGE == OUT_OF_RANGE
    assert "EXPIRY_OUT_OF_RANGE_MESSAGE" in verification.__all__


def test_add_months_zero_is_the_same_day() -> None:
    assert add_months(date(2026, 3, 31), 0) == date(2026, 3, 31)


def test_resolve_uses_the_proposal_when_no_date_is_given() -> None:
    today = date(2026, 12, 12)
    proposal = compute_verified_until(_settings(6), today)

    resolved = resolve_verified_until(None, proposal, today)

    assert resolved == (date(2027, 6, 12), "validity_months")


def test_resolve_a_manual_date_overrides_even_a_later_one() -> None:
    today = date(2026, 12, 12)
    proposal = compute_verified_until(_settings(6), today)

    later = resolve_verified_until(date(2028, 6, 30), proposal, today)
    same_day = resolve_verified_until(today, proposal, today)
    shorter = resolve_verified_until(date(2027, 1, 1), proposal, today)

    assert later == (date(2028, 6, 30), "manual")
    assert same_day == (today, "manual")
    assert shorter == (date(2027, 1, 1), "manual")


@pytest.mark.parametrize(
    ("today", "requested", "ok"),
    [
        (date(2026, 12, 12), date(2026, 12, 12), True),  # exactly today
        (date(2026, 12, 12), date(2026, 12, 11), False),  # one day before
        (date(2026, 12, 12), date(2036, 12, 12), True),  # exactly ten years ahead
        (date(2026, 12, 12), date(2036, 12, 13), False),  # one day after
        # From 29 Feb, ten years ahead is clamped to 28 Feb (2038 is not a leap year).
        (date(2028, 2, 29), date(2038, 2, 28), True),
        (date(2028, 2, 29), date(2038, 3, 1), False),
        (date(2028, 2, 29), date(2028, 2, 28), False),
        # 31 Aug: today and the last allowed day.
        (date(2026, 8, 31), date(2036, 8, 31), True),
        (date(2026, 8, 31), date(2036, 9, 1), False),
        # Absurd but well-formed dates are refused, never a 500.
        (date(2026, 12, 12), date(1, 1, 1), False),
        (date(2026, 12, 12), date(9999, 12, 31), False),
        (date(2026, 12, 12), date(1999, 1, 1), False),
    ],
)
def test_resolve_accepts_a_manual_date_only_from_today_to_ten_years(
    today: date, requested: date, ok: bool
) -> None:
    proposal = compute_verified_until(_settings(6), today)

    if ok:
        assert resolve_verified_until(requested, proposal, today) == (requested, "manual")
        return
    with pytest.raises(ApiError) as excinfo:
        resolve_verified_until(requested, proposal, today)

    assert excinfo.value.error_code == ErrorCode.VERIFICATION_EXPIRY_REQUIRED
    assert excinfo.value.status_code == 400
    assert excinfo.value.message == OUT_OF_RANGE


@pytest.mark.parametrize("months", [1, 6, 60])
def test_resolve_without_a_date_always_has_one(months: int) -> None:
    today = date(2026, 8, 31)

    resolved = resolve_verified_until(None, compute_verified_until(_settings(months), today), today)

    assert resolved.verified_until == add_months(today, months)
    assert resolved.source == "validity_months"
