"""Plain-English Activity log summaries (app/services/audit_summaries.py; #71)."""

from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any

import pytest

from app.core.settings_defaults import SETTINGS_DEFAULTS
from app.models.enums import AuditAction, AuditTarget
from app.services import audit_summaries
from app.services.audit_summaries import (
    TEMPLATES,
    SummaryContext,
    TargetInfo,
    day_month,
    fallback_summary,
    summarize,
    time_words,
)

STUDENT = TargetInfo(label="Riya Shah", name="Riya Shah")
BOOKING = TargetInfo(
    label="Riya Shah · Badminton Court 1 · 11 Dec, 4:00 PM",
    name="Riya Shah",
    court="Badminton Court 1",
    when="11 Dec, 4:00 PM",
)
BLOCK = TargetInfo(
    label="Badminton Court 1 · 12 Dec, 8:00 AM to 12:00 PM",
    court="Badminton Court 1",
    when="12 Dec, 8:00 AM to 12:00 PM",
)
COURT = TargetInfo(label="Badminton Court 1", name="Badminton Court 1")
SPORT = TargetInfo(label="Badminton", name="Badminton")
PROGRAMME = TargetInfo(label="BTech", name="BTech")
SETTINGS = TargetInfo(label="Booking rules", name="Booking rules")
STAFF = TargetInfo(label="Ravi Kumar", name="Ravi Kumar")

# One representative row per action: (target_type, target, details).
FIXTURES: dict[AuditAction, tuple[AuditTarget, TargetInfo, dict[str, Any]]] = {
    AuditAction.ID_APPROVED: (
        AuditTarget.USER,
        STUDENT,
        {
            "before": {"verification_status": "PENDING", "verified_until": None},
            "after": {"verification_status": "APPROVED", "verified_until": "2027-06-11"},
        },
    ),
    AuditAction.ID_BULK_APPROVED: (
        AuditTarget.USER,
        STUDENT,
        {"after": {"verified_until": "2027-06-11"}, "batch_id": "b"},
    ),
    AuditAction.ID_REJECTED: (
        AuditTarget.USER,
        STUDENT,
        {"reason_code": "PHOTO_UNCLEAR", "reason": "Your photo is blurry."},
    ),
    AuditAction.VERIFICATION_UPDATED: (
        AuditTarget.USER,
        STUDENT,
        {"before": {"verified_until": "2027-06-11"}, "after": {"verified_until": "2027-12-11"}},
    ),
    AuditAction.ACCESS_REVOKED: (
        AuditTarget.USER,
        STUDENT,
        {"reason_code": "NOT_AU_ID", "reason": "Not an AU card."},
    ),
    AuditAction.ID_PHOTOS_DELETED: (
        AuditTarget.USER,
        STUDENT,
        {"before": {"photos": "present"}, "after": {"photos": "deleted"}},
    ),
    AuditAction.BOOKING_NO_SHOW: (
        AuditTarget.BOOKING,
        BOOKING,
        {"before": {"status": "CONFIRMED"}, "after": {"status": "NO_SHOW"}},
    ),
    AuditAction.BOOKING_NO_SHOW_UNDONE: (
        AuditTarget.BOOKING,
        BOOKING,
        {"before": {"status": "NO_SHOW"}, "after": {"status": "CONFIRMED"}},
    ),
    AuditAction.BOOKING_CANCELLED_BY_STAFF: (
        AuditTarget.BOOKING,
        BOOKING,
        {"after": {"status": "CANCELLED_BY_ADMIN"}, "reason": "Court flooded"},
    ),
    AuditAction.BOOKING_MANUAL_CREATED: (
        AuditTarget.BOOKING,
        BOOKING,
        {"after": {"status": "CONFIRMED"}, "bypass_quota": False},
    ),
    AuditAction.BLOCK_CREATED: (
        AuditTarget.ADMIN_BLOCK,
        BLOCK,
        {"after": {"reason": "WSP"}, "affected_bookings_count": 3},
    ),
    AuditAction.BLOCK_UPDATED: (
        AuditTarget.ADMIN_BLOCK,
        BLOCK,
        {"before": {"end_time": "11:00"}, "after": {"end_time": "12:00"}},
    ),
    AuditAction.BLOCK_DELETED: (AuditTarget.ADMIN_BLOCK, BLOCK, {"before": {"reason": "WSP"}}),
    AuditAction.SETTINGS_UPDATED: (
        AuditTarget.SYSTEM_SETTINGS,
        SETTINGS,
        {
            "before": {"opening_time": "08:00", "closing_time": "20:00"},
            "after": {"opening_time": "09:00", "closing_time": "21:00"},
            "effective_at": "2026-12-11T09:00:00+05:30",
        },
    ),
    AuditAction.SPORT_CREATED: (AuditTarget.SPORT, SPORT, {"after": {"name": "Badminton"}}),
    AuditAction.SPORT_UPDATED: (
        AuditTarget.SPORT,
        SPORT,
        {"before": {"is_active": True}, "after": {"is_active": False}},
    ),
    AuditAction.VENUE_CREATED: (AuditTarget.VENUE, COURT, {"after": {"capacity": 4}}),
    AuditAction.VENUE_UPDATED: (
        AuditTarget.VENUE,
        COURT,
        {"before": {"capacity": 2}, "after": {"capacity": 4}},
    ),
    AuditAction.PROGRAM_CREATED: (AuditTarget.PROGRAM, PROGRAMME, {"after": {"name": "BTech"}}),
    AuditAction.PROGRAM_UPDATED: (
        AuditTarget.PROGRAM,
        PROGRAMME,
        {"before": {"name": "B.Tech"}, "after": {"name": "BTech"}},
    ),
    AuditAction.STAFF_ADDED: (
        AuditTarget.USER,
        STAFF,
        {"before": None, "after": {"email": "ravi.k@ahduni.edu.in", "role": "reception_admin"}},
    ),
    AuditAction.STAFF_ROLE_CHANGED: (
        AuditTarget.USER,
        STAFF,
        {"before": {"role": "view_only"}, "after": {"role": "reception_admin"}},
    ),
    AuditAction.STAFF_REMOVED: (
        AuditTarget.USER,
        STAFF,
        {"before": {"role": "view_only"}, "after": {"role": "student"}},
    ),
    AuditAction.STAFF_BOOTSTRAPPED: (
        AuditTarget.USER,
        STAFF,
        {"after": {"role": "super_admin"}, "source": "SUPER_ADMIN_EMAILS"},
    ),
    AuditAction.SUPER_ADMIN_GRANTED_CLI: (
        AuditTarget.USER,
        STAFF,
        {"after": {"role": "super_admin"}, "source": "cli"},
    ),
}


def _context(
    target_type: str = AuditTarget.USER,
    target: TargetInfo = STUDENT,
    details: Mapping[str, Any] | None = None,
    *,
    actor: str = "Sonia Mehta",
    target_id: str = "42",
) -> SummaryContext:
    return SummaryContext(
        actor=actor,
        target=target,
        target_type=str(target_type),
        target_id=target_id,
        details=details or {},
    )


def _summary(action: AuditAction, details: Mapping[str, Any] | None = None) -> str:
    target_type, target, fixture = FIXTURES[action]
    return summarize(
        action.value, _context(target_type, target, fixture if details is None else details)
    )


def test_every_action_has_a_template_and_a_fixture() -> None:
    assert set(TEMPLATES) == set(AuditAction)
    assert set(FIXTURES) == set(AuditAction)


@pytest.mark.parametrize("action", list(AuditAction), ids=str)
def test_every_action_renders_a_sentence_from_a_fixture_row(action: AuditAction) -> None:
    sentence = _summary(action)

    assert sentence.strip()
    assert " did " not in sentence  # not the fallback
    assert "None" not in sentence
    assert not sentence.endswith(".")


@pytest.mark.parametrize("action", list(AuditAction), ids=str)
def test_every_action_renders_with_empty_details_and_a_bare_label(action: AuditAction) -> None:
    target_type = FIXTURES[action][0]
    bare = TargetInfo(label=f"{target_type} 42")

    sentence = summarize(action.value, _context(target_type, bare, {}))

    assert sentence.strip()
    assert "None" not in sentence


@pytest.mark.parametrize("action", list(AuditAction), ids=str)
@pytest.mark.parametrize(
    "details",
    [
        {"before": [1, 2], "after": "oops"},
        {"before": {"role": 7, "capacity": "four", "name": None}, "after": {"is_active": "no"}},
        {"affected_bookings_count": True, "reason_code": ["x"], "reason": {"a": 1}},
    ],
)
def test_odd_details_never_raise(action: AuditAction, details: dict[str, Any]) -> None:
    assert _summary(action, details).strip()


def test_issue_examples() -> None:
    assert _summary(AuditAction.BOOKING_NO_SHOW) == (
        "Sonia Mehta marked Riya Shah as no-show (Badminton Court 1, 11 Dec, 4:00 PM)"
    )
    assert _summary(AuditAction.STAFF_ROLE_CHANGED) == (
        "Sonia Mehta changed Ravi Kumar's role from View only to Reception admin"
    )
    assert _summary(AuditAction.VENUE_UPDATED) == (
        "Sonia Mehta changed Badminton Court 1 from 2 to 4 players per slot"
    )
    assert _summary(AuditAction.SETTINGS_UPDATED) == (
        "Sonia Mehta changed booking rules: opening time and closing time"
    )
    assert _summary(AuditAction.BLOCK_CREATED) == (
        'Sonia Mehta blocked Badminton Court 1 on 12 Dec, 8:00 AM to 12:00 PM for "WSP" '
        "(3 bookings cancelled)"
    )


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        (
            AuditAction.ID_APPROVED,
            "Sonia Mehta approved Riya Shah's ID (can book until 11 Jun 2027)",
        ),
        (
            AuditAction.ID_BULK_APPROVED,
            "Sonia Mehta approved Riya Shah's ID (bulk approval, can book until 11 Jun 2027)",
        ),
        (AuditAction.ID_REJECTED, "Sonia Mehta rejected Riya Shah's ID: photo blurry or dark"),
        (AuditAction.ACCESS_REVOKED, "Sonia Mehta revoked Riya Shah's access: not an AU ID card"),
        (
            AuditAction.VERIFICATION_UPDATED,
            "Sonia Mehta updated Riya Shah's access end date (can book until 11 Dec 2027)",
        ),
        (AuditAction.ID_PHOTOS_DELETED, "Sonia Mehta deleted Riya Shah's ID photos"),
        (
            AuditAction.BOOKING_NO_SHOW_UNDONE,
            "Sonia Mehta undid the no-show for Riya Shah (Badminton Court 1, 11 Dec, 4:00 PM)",
        ),
        (
            AuditAction.BOOKING_CANCELLED_BY_STAFF,
            "Sonia Mehta cancelled Riya Shah's booking (Badminton Court 1, 11 Dec, 4:00 PM)",
        ),
        (
            AuditAction.BOOKING_MANUAL_CREATED,
            "Sonia Mehta booked a spot for Riya Shah (Badminton Court 1, 11 Dec, 4:00 PM)",
        ),
        (
            AuditAction.BLOCK_UPDATED,
            "Sonia Mehta changed the block on Badminton Court 1 on 12 Dec, 8:00 AM to 12:00 PM",
        ),
        (
            AuditAction.BLOCK_DELETED,
            "Sonia Mehta removed the block on Badminton Court 1 on 12 Dec, 8:00 AM to 12:00 PM",
        ),
        (AuditAction.SPORT_CREATED, "Sonia Mehta added the sport Badminton"),
        (AuditAction.SPORT_UPDATED, "Sonia Mehta closed Badminton"),
        (AuditAction.VENUE_CREATED, "Sonia Mehta added Badminton Court 1 (4 players per slot)"),
        (AuditAction.PROGRAM_CREATED, "Sonia Mehta added the programme BTech"),
        (AuditAction.PROGRAM_UPDATED, "Sonia Mehta renamed B.Tech to BTech"),
        (AuditAction.STAFF_ADDED, "Sonia Mehta added Ravi Kumar to staff as Reception admin"),
        (AuditAction.STAFF_REMOVED, "Sonia Mehta removed Ravi Kumar from staff (was View only)"),
        (
            AuditAction.STAFF_BOOTSTRAPPED,
            "Ravi Kumar became a Super admin at first sign-in (SUPER_ADMIN_EMAILS)",
        ),
        (
            AuditAction.SUPER_ADMIN_GRANTED_CLI,
            "Ravi Kumar was made a Super admin from the command line",
        ),
    ],
)
def test_sentences(action: AuditAction, expected: str) -> None:
    assert _summary(action) == expected


def test_block_series_reads_from_and_to() -> None:
    series = TargetInfo(
        label="Table Tennis · Table 2 · 15 Dec to 9 Jun (repeating)",
        court="Table Tennis · Table 2",
        when="15 Dec to 9 Jun (repeating)",
    )
    details = {"after": {"reason": "Team practice", "days": 50}}

    sentence = summarize(
        AuditAction.BLOCK_CREATED.value, _context(AuditTarget.BLOCK_SERIES, series, details)
    )

    assert sentence == (
        "Sonia Mehta blocked Table Tennis · Table 2 from 15 Dec to 9 Jun (repeating) for "
        '"Team practice"'
    )


@pytest.mark.parametrize(
    ("count", "phrase"),
    [
        (0, " (no bookings cancelled)"),
        (1, " (1 booking cancelled)"),
        (5, " (5 bookings cancelled)"),
    ],
)
def test_cancelled_booking_counts(count: int, phrase: str) -> None:
    details = {"after": {"is_active": False}, "affected_bookings_count": count}

    assert _summary(AuditAction.VENUE_UPDATED, details) == (
        f"Sonia Mehta closed Badminton Court 1{phrase}"
    )


def test_a_whole_court_and_several_changes() -> None:
    details = {
        "before": {"capacity": 1, "name": "Tennis"},
        "after": {"capacity": 2, "name": "Tennis Court", "is_active": True},
    }

    assert _summary(AuditAction.VENUE_UPDATED, details) == (
        "Sonia Mehta changed Badminton Court 1 from 1 to 2 players per slot, renamed Tennis to "
        "Tennis Court and reopened Badminton Court 1"
    )
    assert _summary(AuditAction.VENUE_CREATED, {"after": {"capacity": 1}}) == (
        "Sonia Mehta added Badminton Court 1 (whole court)"
    )


def test_settings_words_are_plain_and_deduplicated() -> None:
    details = {
        "before": {"verification_validity_months": 6, "expiry_reminder_days": 30},
        "after": {"verification_validity_months": 12, "expiry_reminder_days": 14, "new_thing": 1},
    }

    assert _summary(AuditAction.SETTINGS_UPDATED, details) == (
        "Sonia Mehta changed booking rules: how long approval lasts, expiry reminder and new thing"
    )
    assert _summary(AuditAction.SETTINGS_UPDATED, {}) == "Sonia Mehta changed booking rules"


def test_a_schedule_change_names_only_the_time_that_changed() -> None:
    # #69 keeps both hours in before/after (and effective_at) when either changes, so that
    # utilisation can rebuild the day; the sentence names only the values that differ.
    details = {
        "before": {"opening_time": "08:00", "closing_time": "20:00", "slot_duration_mins": 60},
        "after": {"opening_time": "08:00", "closing_time": "21:00", "slot_duration_mins": 45},
        "effective_at": "2026-12-14T14:20:00+05:30",
    }

    assert _summary(AuditAction.SETTINGS_UPDATED, details) == (
        "Sonia Mehta changed booking rules: closing time and booking length"
    )


def test_settings_are_named_in_the_order_of_the_booking_rules_page() -> None:
    # JSONB keeps keys shortest first, so a stored row reads back closing_time before
    # opening_time; the sentence follows the page (SETTING_WORDS), unknown keys last.
    details = {
        "before": {"new_thing": 0, "closing_time": "20:00", "opening_time": "08:00"},
        "after": {"new_thing": 1, "closing_time": "21:00", "opening_time": "07:00"},
    }

    assert _summary(AuditAction.SETTINGS_UPDATED, details) == (
        "Sonia Mehta changed booking rules: opening time, closing time and new thing"
    )


def test_settings_keys_with_the_same_value_before_and_after_are_not_named() -> None:
    same = {"before": {"opening_time": "08:00"}, "after": {"opening_time": "08:00"}}
    only_before = {"before": {"expiry_reminder_days": 30}, "after": {}}

    assert _summary(AuditAction.SETTINGS_UPDATED, same) == "Sonia Mehta changed booking rules"
    assert _summary(AuditAction.SETTINGS_UPDATED, only_before) == (
        "Sonia Mehta changed booking rules: expiry reminder"
    )


def test_settings_words_cover_exactly_the_current_settings() -> None:
    # One plain word per system_settings column of today's schema (migration 0012 dropped the
    # academic-year-end pair; ADR-012), so a new setting cannot slip in unnamed.
    assert set(audit_summaries.SETTING_WORDS) == set(SETTINGS_DEFAULTS)


def test_a_key_of_a_removed_column_still_reads_plainly() -> None:
    # Rows are immutable: an old SETTINGS_UPDATED / PROGRAM_UPDATED row can name a column that no
    # longer exists. It still renders, in humanised words, without raising.
    settings = {
        "before": {"academic_year_end_month": None},
        "after": {"academic_year_end_month": 5},
    }
    program = {"before": {"duration_years": 4}, "after": {"duration_years": 5}}

    assert _summary(AuditAction.SETTINGS_UPDATED, settings) == (
        "Sonia Mehta changed booking rules: academic year end month"
    )
    assert summarize(
        AuditAction.PROGRAM_UPDATED.value, _context(AuditTarget.PROGRAM, PROGRAMME, program)
    ) == ("Sonia Mehta changed the programme BTech's duration years")


def test_a_deleted_staff_invitation() -> None:
    target = TargetInfo(label="kunal.shah@ahduni.edu.in")
    details = {"before": {"role": "view_only"}, "deleted": True}

    sentence = summarize(
        AuditAction.STAFF_REMOVED.value, _context(AuditTarget.USER, target, details)
    )

    assert sentence == (
        "Sonia Mehta removed kunal.shah@ahduni.edu.in from staff (was View only) and deleted the "
        "unused invitation"
    )


def test_a_promoted_student_and_a_bare_booking_label() -> None:
    details = {"before": {"role": "student"}, "after": {"role": "view_only"}}
    assert _summary(AuditAction.STAFF_ADDED, details) == (
        "Sonia Mehta added Ravi Kumar (an existing student account) to staff as View only"
    )

    bare = TargetInfo(label="booking 42")
    assert summarize(
        AuditAction.BOOKING_NO_SHOW.value, _context(AuditTarget.BOOKING, bare, {})
    ) == ("Sonia Mehta marked booking 42 as no-show")


def test_an_unknown_action_falls_back_to_the_generic_sentence() -> None:
    sentence = summarize("COURT_PAINTED", _context("venue", COURT, {}, target_id="7"))

    assert sentence == "Sonia Mehta did COURT_PAINTED on venue 7"
    assert sentence == fallback_summary(
        "COURT_PAINTED", actor="Sonia Mehta", target_type="venue", target_id="7"
    )


def test_a_failing_template_falls_back_without_logging_details(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(ctx: SummaryContext) -> str:
        raise RuntimeError(f"boom {ctx.details['reason']}")

    monkeypatch.setitem(audit_summaries.TEMPLATES, AuditAction.SPORT_CREATED, broken)

    with caplog.at_level("WARNING"):
        sentence = summarize(
            AuditAction.SPORT_CREATED.value,
            _context(AuditTarget.SPORT, SPORT, {"reason": "secret student text"}, target_id="3"),
        )

    assert sentence == "Sonia Mehta did SPORT_CREATED on sport 3"
    assert "RuntimeError" in caplog.text
    assert "secret student text" not in caplog.text


def test_a_blank_sentence_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(audit_summaries.TEMPLATES, AuditAction.SPORT_CREATED, lambda _ctx: " ")

    sentence = summarize(AuditAction.SPORT_CREATED.value, _context(AuditTarget.SPORT, SPORT, {}))

    assert sentence == "Sonia Mehta did SPORT_CREATED on sport 42"


def test_time_and_date_words() -> None:
    assert day_month(date(2026, 12, 11)) == "11 Dec"
    # 10:30 UTC is 4:00 PM IST.
    assert time_words(datetime(2026, 12, 11, 10, 30, tzinfo=UTC)) == "4:00 PM"
    assert time_words(datetime(2026, 12, 11, 18, 30, tzinfo=UTC)) == "12:00 AM"
    assert time_words(datetime(2026, 12, 11, 6, 30, tzinfo=UTC)) == "12:00 PM"
    assert time_words(datetime(2026, 12, 11, 2, 40, tzinfo=UTC)) == "8:10 AM"


@pytest.mark.parametrize(
    ("action", "details", "sentence"),
    [
        # A verified_until that is not an ISO date is shown as stored.
        (
            AuditAction.ID_APPROVED,
            {"after": {"verified_until": "end of term"}},
            "Sonia Mehta approved Riya Shah's ID (can book until end of term)",
        ),
        # Bulk approval (#41) writes ID_APPROVED with details.bulk = true and a batch_id.
        (
            AuditAction.ID_APPROVED,
            {"after": {"verified_until": "2027-06-11"}, "bulk": True, "batch_id": "b"},
            "Sonia Mehta approved Riya Shah's ID (bulk approval, can book until 11 Jun 2027)",
        ),
        (
            AuditAction.ID_APPROVED,
            {"bulk": True},
            "Sonia Mehta approved Riya Shah's ID (bulk approval)",
        ),
        # Only a real JSON true counts; anything else reads as a single approval.
        (
            AuditAction.ID_APPROVED,
            {"after": {"verified_until": "2027-06-11"}, "bulk": "true"},
            "Sonia Mehta approved Riya Shah's ID (can book until 11 Jun 2027)",
        ),
        (
            AuditAction.ID_APPROVED,
            {"after": {"verified_until": "2027-06-11"}, "bulk": 1},
            "Sonia Mehta approved Riya Shah's ID (can book until 11 Jun 2027)",
        ),
        # Only the new name or role known (an old row without "before").
        (
            AuditAction.SPORT_UPDATED,
            {"after": {"name": "Squash"}},
            "Sonia Mehta renamed it to Squash",
        ),
        (
            AuditAction.STAFF_ROLE_CHANGED,
            {"after": {"role": "view_only"}},
            "Sonia Mehta changed Ravi Kumar's role to View only",
        ),
        (AuditAction.STAFF_ROLE_CHANGED, {}, "Sonia Mehta changed Ravi Kumar's role"),
        (
            AuditAction.VENUE_UPDATED,
            {"after": {"capacity": 1}},
            "Sonia Mehta set Badminton Court 1 to whole court",
        ),
        (
            AuditAction.VENUE_UPDATED,
            {"after": {"capacity": 6}},
            "Sonia Mehta set Badminton Court 1 to 6 players per slot",
        ),
        (
            AuditAction.PROGRAM_UPDATED,
            {"before": {"is_active": True}, "after": {"is_active": False}},
            "Sonia Mehta turned off the programme BTech",
        ),
        (
            AuditAction.PROGRAM_UPDATED,
            {"after": {"is_active": True, "name": "B.Tech"}},
            "Sonia Mehta renamed it to B.Tech and turned on the programme BTech",
        ),
        (AuditAction.PROGRAM_UPDATED, {}, "Sonia Mehta changed the programme BTech"),
        # #67: a programme added switched off is not offered at sign-up; an old row without
        # is_active (or with an odd value) reads as a plain add.
        (
            AuditAction.PROGRAM_CREATED,
            {"after": {"name": "BTech", "is_active": False}},
            "Sonia Mehta added the programme BTech (hidden from sign-up)",
        ),
        (
            AuditAction.PROGRAM_CREATED,
            {"after": {"name": "BTech", "is_active": True}},
            "Sonia Mehta added the programme BTech",
        ),
        (
            AuditAction.PROGRAM_CREATED,
            {"after": {"name": "BTech", "is_active": "false"}},
            "Sonia Mehta added the programme BTech",
        ),
        # An unknown role value is humanised rather than dropped.
        (
            AuditAction.STAFF_ADDED,
            {"after": {"role": "court_marshal"}},
            "Sonia Mehta added Ravi Kumar to staff as court marshal",
        ),
    ],
)
def test_partial_and_old_shapes_still_read_plainly(
    action: AuditAction, details: dict[str, Any], sentence: str
) -> None:
    assert _summary(action, details) == sentence
