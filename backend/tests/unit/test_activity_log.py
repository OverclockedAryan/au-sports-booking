"""Activity log helpers without a database: redaction and court labels (#71)."""

from datetime import date, datetime, time

import pytest

from app.core.errors import ApiError
from app.core.time import IST
from app.repositories.audit_logs import AuditLogFilters
from app.repositories.audit_targets import CourtName, UserName
from app.services import activity_log
from app.services.activity_log import (
    MAX_DETAILS_DEPTH,
    REDACTED,
    TRUNCATED,
    court_label,
    redact_details,
)

PHOTO_PATH = "3f/3f9c0a1b2c3d4e5f60718293a4b5c6d7.webp"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"


def test_ordinary_details_pass_through() -> None:
    details = {
        "before": {"role": "view_only", "capacity": 2, "is_active": True, "note": None},
        "after": {"email": "ravi.k@ahduni.edu.in", "weekdays": [0, 2]},
        "reason": "Court flooded",
        "request_id": "req-0123456789",
    }

    assert redact_details(details) == details


@pytest.mark.parametrize(
    "key",
    ["id_card_front_path", "ID_CARD_BACK_PATH", "access_token", "Cookie", "csrf", "jwt", "secret"],
)
def test_secret_keys_are_masked_at_any_depth(key: str) -> None:
    details = {"after": {"nested": [{key: "value", "kept": 1}]}, key: "value"}

    assert redact_details(details) == {
        "after": {"nested": [{key: REDACTED, "kept": 1}]},
        key: REDACTED,
    }


def test_photo_paths_and_jwts_in_values_are_masked() -> None:
    details = {
        "before": {"photo": PHOTO_PATH},
        "after": {"photos": [PHOTO_PATH, "deleted"]},
        "note": f"token {JWT} pasted",
    }

    assert redact_details(details) == {
        "before": {"photo": REDACTED},
        "after": {"photos": [REDACTED, "deleted"]},
        "note": f"token {REDACTED} pasted",
    }


@pytest.mark.parametrize(
    ("value", "masked"),
    [
        (f"deleted {PHOTO_PATH} and more", f"deleted {REDACTED} and more"),
        (f"/data/id_cards/{PHOTO_PATH}", f"/data/id_cards/{REDACTED}"),
        (f"{PHOTO_PATH}\n", f"{REDACTED}\n"),
        (f"{PHOTO_PATH},{PHOTO_PATH}", f"{REDACTED},{REDACTED}"),
        (PHOTO_PATH.upper(), REDACTED),
        ("3f/3f9c0a1b.webp", "3f/3f9c0a1b.webp"),
    ],
)
def test_photo_paths_inside_longer_strings_are_masked(value: str, masked: str) -> None:
    assert redact_details({"note": value, "after": [value]}) == {"note": masked, "after": [masked]}


def test_photo_paths_and_jwts_used_as_keys_are_masked_with_their_values() -> None:
    details = {
        "after": {"files": {PHOTO_PATH: "deleted", f"old {PHOTO_PATH}": {"size": 1}}},
        JWT: "seen",
        f"Bearer {JWT}": ["x"],
        "kept": {"plain": "value"},
    }

    assert redact_details(details) == {
        "after": {"files": {REDACTED: REDACTED, f"old {REDACTED}": REDACTED}},
        REDACTED: REDACTED,
        f"Bearer {REDACTED}": REDACTED,
        "kept": {"plain": "value"},
    }


def _nest(levels: int, leaf: object) -> object:
    value = leaf
    for n in range(levels):
        value = {"n": value} if n % 2 else [value]
    return value


def test_details_nested_deeper_than_the_limit_are_truncated() -> None:
    # details itself is level 0, so details["a"] is level 1 and _nest(k, leaf) puts leaf at k + 1.
    deepest_kept = MAX_DETAILS_DEPTH - 1

    kept = redact_details({"a": _nest(deepest_kept - 1, {"password": "p", "leaf": 1})})
    cut = redact_details({"a": _nest(deepest_kept, {"leaf": 1})})
    scalar = redact_details({"a": _nest(deepest_kept, "leaf")})

    assert kept == {"a": _nest(deepest_kept - 1, {"password": REDACTED, "leaf": 1})}
    assert cut == {"a": _nest(deepest_kept, TRUNCATED)}
    # Only containers are cut: a scalar one level deeper is kept.
    assert scalar == {"a": _nest(deepest_kept, "leaf")}


def test_very_deep_details_do_not_recurse_without_end() -> None:
    value: object = "x"
    for _ in range(5_000):
        value = {"n": [value]}

    redacted = redact_details({"a": value})

    level: object = redacted["a"]
    for _ in range(MAX_DETAILS_DEPTH - 1):
        assert isinstance(level, dict | list)
        level = level["n"] if isinstance(level, dict) else level[0]
    assert level == TRUNCATED


@pytest.mark.parametrize("value", [None, [], "text", 3])
def test_details_that_are_not_an_object_become_empty(value: object) -> None:
    assert redact_details(value) == {}


@pytest.mark.parametrize(
    ("venue", "sport", "label"),
    [
        ("Badminton Court 1", "Badminton", "Badminton Court 1"),
        ("Tennis Court", "Tennis", "Tennis Court"),
        ("Table 1", "Table Tennis", "Table Tennis · Table 1"),
        ("court 2", "BADMINTON", "BADMINTON · court 2"),
        ("badminton hall", "Badminton", "badminton hall"),
    ],
)
def test_court_label(venue: str, sport: str, label: str) -> None:
    assert court_label(CourtName(venue_name=venue, sport_name=sport)) == label


def _filters(
    *,
    q: str | None = None,
    target_id: str | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
) -> AuditLogFilters:
    return activity_log._filters(
        actor_id=None,
        action_type=None,
        target_type=None,
        target_id=target_id,
        from_date=from_date,
        to_date=to_date,
        q=q,
    )


def test_search_length_is_checked_after_trimming() -> None:
    assert _filters(q=f"  {'x' * 100}  ").q == "x" * 100
    with pytest.raises(ApiError) as exc_info:
        _filters(q="x" * 101)
    assert exc_info.value.status_code == 422
    assert exc_info.value.message == "Search must be no more than 100 characters."


@pytest.mark.parametrize(
    ("q", "target_id", "message"),
    [
        ("ri\x00ya", None, activity_log.SEARCH_BAD_CHARACTER),
        (" \x00\x00 ", None, activity_log.SEARCH_BAD_CHARACTER),
        (None, "7\x00", activity_log.TARGET_ID_BAD_CHARACTER),
    ],
)
def test_a_nul_in_a_text_filter_is_422(q: str | None, target_id: str | None, message: str) -> None:
    # PostgreSQL text cannot hold NUL; letting it through would be a 500.
    with pytest.raises(ApiError) as exc_info:
        _filters(q=q, target_id=target_id)

    assert (exc_info.value.status_code, exc_info.value.message) == (422, message)


def test_maximum_date_keeps_an_inclusive_upper_bound_without_overflow() -> None:
    filters = _filters(from_date=date.max, to_date=date.max)

    assert filters.created_from == datetime.combine(date.max, time.min, tzinfo=IST)
    assert filters.created_before is None
    assert filters.created_through == datetime.combine(date.max, time.max, tzinfo=IST)


def test_minimum_date_means_no_lower_bound_rather_than_a_year_0_timestamp() -> None:
    filters = _filters(from_date=date.min, to_date=date.min)

    assert filters.created_from is None
    assert filters.created_before == datetime.combine(date(1, 1, 2), time.min, tzinfo=IST)
    assert _filters(from_date=date(1, 1, 2)).created_from == datetime.combine(
        date(1, 1, 2), time.min, tzinfo=IST
    )


@pytest.mark.parametrize(
    ("full_name", "email", "person"),
    [
        ("Riya Shah", "riya@ahduni.edu.in", "Riya Shah"),
        ("  ", "riya@ahduni.edu.in", "riya@ahduni.edu.in"),
        (None, " riya@ahduni.edu.in ", "riya@ahduni.edu.in"),
        (None, "  ", None),
        (None, None, None),
    ],
)
def test_a_person_reads_as_name_else_email(
    full_name: str | None, email: str | None, person: str | None
) -> None:
    assert activity_log._person(UserName(full_name=full_name, email=email)) == person
