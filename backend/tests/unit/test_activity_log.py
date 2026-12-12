"""Activity log helpers without a database: redaction and court labels (#71)."""

import pytest

from app.repositories.audit_targets import CourtName
from app.services.activity_log import REDACTED, court_label, redact_details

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
