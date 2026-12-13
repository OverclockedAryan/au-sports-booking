"""``PATCH /api/v1/admin/settings`` under attack (#69): bounds, type confusion, odd keys and bodies,
refused callers, and the next request seeing what was saved.

Every refusal must leave ``system_settings`` and ``audit_logs`` exactly as they were. Clock:
Monday 2026-12-14, 2:20 PM IST; documented defaults (08:00-20:00, 60-minute slots, walk-in
cutoff 15, no-show wait 10).
"""

import random
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.core.time import IST
from app.models import AuditLog, User
from app.models.enums import Role
from app.services.settings_rules import INT_RULES, SETTING_MESSAGES, UNKNOWN_FIELD_MESSAGE
from tests.conftest import ClientAs, FreezeTime, FrozenClock
from tests.factories import make_booking, make_settings, make_staff, make_student, make_venue

pytestmark = pytest.mark.db

SETTINGS = "/api/v1/admin/settings"
SLOTS = "/api/v1/slots"
BOOKINGS = "/api/v1/bookings"
ROSTER = "/api/v1/admin/bookings/roster"
NOW = "2026-12-14T14:20:00+05:30"

DEFAULTS_JSON: dict[str, Any] = {
    "opening_time": "08:00",
    "closing_time": "20:00",
    "slot_duration_mins": 60,
    "block_granularity_mins": 15,
    "max_block_series_days": 183,
    "quota_scope": "per_sport",
    "default_daily_quota": 1,
    "max_courts_per_day": None,
    "walk_in_cutoff_mins": 15,
    "enable_self_cancellation": True,
    "self_cancel_cutoff_mins": 30,
    "advance_booking_days": 0,
    "no_show_after_mins": 10,
    "id_approver_roles": ["super_admin", "reception_admin"],
    "verification_validity_months": 6,
    "expiry_reminder_days": 30,
}


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, 14, hour, minute, tzinfo=IST)


@pytest.fixture(autouse=True)
def clock(frozen_time: FreezeTime) -> FrozenClock:
    return frozen_time(NOW)


@pytest.fixture
async def super_admin(db_session: AsyncSession) -> User:
    await make_settings(db_session)
    return await make_staff(db_session, role=Role.SUPER_ADMIN, full_name="Sonia Mehta")


@pytest.fixture
def admin(super_admin: User, client_as: ClientAs) -> httpx.AsyncClient:
    return client_as(super_admin)


async def _rules(client: httpx.AsyncClient) -> dict[str, Any]:
    resp = await client.get(SETTINGS)
    assert resp.status_code == 200, resp.text
    return {key: value for key, value in resp.json().items() if key in DEFAULTS_JSON}


async def _audit_count(db: AsyncSession) -> int:
    return (await db.scalar(select(func.count()).select_from(AuditLog))) or 0


async def _assert_untouched(client: httpx.AsyncClient, db: AsyncSession) -> None:
    assert await _rules(client) == DEFAULTS_JSON
    assert await _audit_count(db) == 0


def _field_errors(resp: httpx.Response) -> dict[str, str]:
    assert resp.status_code == 400, resp.text
    body = resp.json()
    assert body["error_code"] == "INVALID_SETTINGS", body
    errors: dict[str, str] = body["details"]["field_errors"]
    return errors


# --- Every whole-number setting at and just past its limits (from INT_RULES) -------------------

# A walk-in cutoff must be shorter than a booking: its top value needs longer bookings, and the
# shortest booking needs a shorter cutoff than the default 15.
_COMPANIONS: dict[str, dict[str, Any]] = {
    "walk_in_cutoff_mins": {"slot_duration_mins": 240},
    "slot_duration_mins": {"walk_in_cutoff_mins": 10},
}


def _at_limits() -> list[tuple[str, int]]:
    cases: list[tuple[str, int]] = []
    for key, rule in INT_RULES.items():
        values = rule.choices or (rule.low, rule.high)
        cases.extend((key, value) for value in values)
    return cases


def _past_limits() -> list[tuple[str, int]]:
    cases: list[tuple[str, int]] = []
    for key, rule in INT_RULES.items():
        cases += [(key, rule.low - 1), (key, rule.high + 1), (key, -(2**31)), (key, 2**63)]
        if rule.step > 1:
            cases.append((key, rule.low + 1))
        if rule.choices:
            gaps = sorted(set(range(rule.low, rule.high + 1)) - set(rule.choices))
            cases += [(key, gaps[0]), (key, gaps[-1])]
    return cases


@pytest.mark.parametrize(("key", "value"), _at_limits())
async def test_every_limit_itself_is_accepted(
    admin: httpx.AsyncClient, key: str, value: int
) -> None:
    body = {key: value, **_COMPANIONS.get(key, {})}

    resp = await admin.patch(SETTINGS, json=body)

    assert resp.status_code == 200, resp.text
    assert resp.json()["settings"][key] == value


@pytest.mark.parametrize(("key", "value"), _past_limits())
async def test_one_past_a_limit_is_refused_and_nothing_is_saved(
    admin: httpx.AsyncClient, db_session: AsyncSession, key: str, value: int
) -> None:
    body = {key: value, **_COMPANIONS.get(key, {})}

    resp = await admin.patch(SETTINGS, json=body)

    assert _field_errors(resp) == {key: SETTING_MESSAGES[key]}
    await _assert_untouched(admin, db_session)


# --- Type confusion ------------------------------------------------------------------------------

_NOT_WHOLE_NUMBERS: list[object] = [
    "60",
    60.0,
    1e1,
    True,
    False,
    [60],
    {"value": 60},
    "",
    "\uff16\uff10",
]
_NOT_TIMES: list[object] = [
    "08:00 ",
    " 08:00",
    "08:00\n",
    "08:00\x00",
    "8:00",
    "08.00",
    "0800",
    "08:00:00",
    "08:00Z",
    "08:00+05:30",
    "T08:00",
    "\u0660\u0668:\u0660\u0660",  # Arabic-Indic digits
    "\uff10\uff18:\uff10\uff10",  # full-width digits
    "-1:00",
    "24:00",
    "23:60",
    480,
    True,
    [],
    {},
    None,
]
_NOT_BOOLEANS: list[object] = [0, 1, "true", "false", "", None, [], {}, "True"]
_NOT_SCOPES: list[object] = ["per_sport ", "Per_Sport", "per-sport", "", 1, None, ["per_sport"]]
_NOT_ROLE_LISTS: list[object] = [
    [["super_admin"]],
    [None],
    [1],
    [True],
    ["super_admin", None],
    ["super_admin", "SUPER_ADMIN"],
    ["super_admin", "super_admin "],
    ["super_admin", "student"],
    {"super_admin": True},
    "super_admin,reception_admin",
    "",
    0,
]


def _type_cases() -> list[tuple[str, object]]:
    cases: list[tuple[str, object]] = []
    for key, rule in INT_RULES.items():
        cases += [(key, value) for value in _NOT_WHOLE_NUMBERS]
        if not rule.nullable:
            cases.append((key, None))
    cases += [(key, value) for key in ("opening_time", "closing_time") for value in _NOT_TIMES]
    cases += [("enable_self_cancellation", value) for value in _NOT_BOOLEANS]
    cases += [("quota_scope", value) for value in _NOT_SCOPES]
    cases += [("id_approver_roles", value) for value in _NOT_ROLE_LISTS]
    return cases


@pytest.mark.parametrize(("key", "value"), _type_cases())
async def test_a_value_of_the_wrong_type_is_refused_with_the_rule_sentence(
    admin: httpx.AsyncClient, db_session: AsyncSession, key: str, value: object
) -> None:
    resp = await admin.patch(SETTINGS, json={key: value})

    assert _field_errors(resp) == {key: SETTING_MESSAGES[key]}
    await _assert_untouched(admin, db_session)


@pytest.mark.parametrize("literal", [b"NaN", b"Infinity", b"-Infinity", b"1e400", b"-0.0"])
async def test_non_finite_and_float_literals_are_not_numbers_of_minutes(
    admin: httpx.AsyncClient, db_session: AsyncSession, literal: bytes
) -> None:
    resp = await admin.patch(
        SETTINGS,
        content=b'{"no_show_after_mins": ' + literal + b"}",
        headers={"Content-Type": "application/json"},
    )

    assert _field_errors(resp) == {"no_show_after_mins": SETTING_MESSAGES["no_show_after_mins"]}
    await _assert_untouched(admin, db_session)


async def test_negative_zero_is_zero(admin: httpx.AsyncClient) -> None:
    resp = await admin.patch(
        SETTINGS,
        content=b'{"walk_in_cutoff_mins": -0}',
        headers={"Content-Type": "application/json"},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["settings"]["walk_in_cutoff_mins"] == 0


async def test_a_repeated_key_counts_once_with_its_last_value(
    admin: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    headers = {"Content-Type": "application/json"}

    bad_last = await admin.patch(
        SETTINGS, content=b'{"slot_duration_mins": 30, "slot_duration_mins": 999}', headers=headers
    )
    assert _field_errors(bad_last) == {"slot_duration_mins": SETTING_MESSAGES["slot_duration_mins"]}
    await _assert_untouched(admin, db_session)

    good_last = await admin.patch(
        SETTINGS, content=b'{"slot_duration_mins": 999, "slot_duration_mins": 30}', headers=headers
    )
    assert good_last.status_code == 200, good_last.text
    assert good_last.json()["settings"]["slot_duration_mins"] == 30


# --- Unknown and odd keys ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "OPENING_TIME",
        "opening_time ",
        " opening_time",
        "opening-time",
        "opening_t\u0456me",  # Cyrillic i
        "opening_time\x00",
        "\x00",
        "",
        "__proto__",
        "constructor",
        "'; DROP TABLE system_settings; --",
        "settings.opening_time",
        "k" * 10_000,
        "\U0001f3f8",
    ],
)
async def test_an_unknown_key_is_refused_by_name_and_nothing_is_saved(
    admin: httpx.AsyncClient, db_session: AsyncSession, key: str
) -> None:
    resp = await admin.patch(SETTINGS, json={key: "09:00", "opening_time": "09:00"})

    assert _field_errors(resp) == {key: UNKNOWN_FIELD_MESSAGE}
    await _assert_untouched(admin, db_session)


async def test_thousands_of_unknown_keys_get_one_short_message(
    admin: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    body = {f"key_{index}": index for index in range(5_000)}

    resp = await admin.patch(SETTINGS, json=body)

    assert len(_field_errors(resp)) == 5_000
    assert resp.json()["message"] == UNKNOWN_FIELD_MESSAGE
    await _assert_untouched(admin, db_session)


@pytest.mark.parametrize(
    "content",
    [
        b'{"\\ud800": 1}',
        b'{"opening_time": "09:00", "x\\udbff\\udbff": 1}',
        b'{"opening_time": "\\ud800"}',
        b'{"id_approver_roles": ["super_admin", "\\udfff"]}',
    ],
)
async def test_a_lone_surrogate_is_refused_never_a_server_error(
    admin: httpx.AsyncClient, db_session: AsyncSession, content: bytes
) -> None:
    resp = await admin.patch(
        SETTINGS, content=content, headers={"Content-Type": "application/json"}
    )

    assert resp.status_code in (400, 422), resp.text
    assert resp.json()["error_code"] in ("INVALID_SETTINGS", "VALIDATION_ERROR")
    await _assert_untouched(admin, db_session)


async def test_an_unknown_key_with_a_lone_surrogate_is_named_with_a_replacement_character(
    admin: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    resp = await admin.patch(
        SETTINGS,
        content=b'{"bad\\ud800key": 1, "opening_time": "09:00"}',
        headers={"Content-Type": "application/json"},
    )

    assert _field_errors(resp) == {"bad\ufffdkey": UNKNOWN_FIELD_MESSAGE}
    await _assert_untouched(admin, db_session)


@pytest.mark.parametrize(
    ("content", "content_type"),
    [
        (b"", "application/json"),
        (b"opening_time=09:00", "application/x-www-form-urlencoded"),
        (b'{"opening_time": "09:00"}', "text/plain"),
        (b"\xff\xfe{}", "application/json"),
        (b'{"opening_time": "09:00"', "application/json"),
        (b"[" * 10_000 + b"]" * 10_000, "application/json"),
    ],
)
async def test_a_body_that_is_not_a_json_object_changes_nothing(
    admin: httpx.AsyncClient, db_session: AsyncSession, content: bytes, content_type: str
) -> None:
    resp = await admin.patch(SETTINGS, content=content, headers={"Content-Type": content_type})

    assert resp.status_code in (400, 422), resp.text
    assert resp.json()["error_code"] in ("VALIDATION_ERROR", "INVALID_SETTINGS")
    await _assert_untouched(admin, db_session)


_FUZZ_SEED = 69
_FUZZ_VALUES: list[object] = [
    None,
    True,
    False,
    0,
    -1,
    1,
    5,
    15,
    59,
    60,
    61,
    240,
    10**12,
    0.5,
    "",
    "08:00",
    "20:00",
    "23:59",
    "00:00",
    "per_court",
    ["super_admin"],
    ["reception_admin"],
    [],
    {},
]


async def test_random_patches_either_save_valid_rules_or_change_nothing(
    admin: httpx.AsyncClient, db_session: AsyncSession, clock: FrozenClock
) -> None:
    rng = random.Random(_FUZZ_SEED)  # noqa: S311 - seeded: the same bodies on every run
    keys = list(DEFAULTS_JSON)
    expected = dict(DEFAULTS_JSON)
    for _ in range(60):
        body = {key: rng.choice(_FUZZ_VALUES) for key in rng.sample(keys, rng.randint(1, 4))}
        resp = await admin.patch(SETTINGS, json=body)
        assert resp.status_code in (200, 400), (body, resp.text)
        if resp.status_code == 200:
            saved = resp.json()["settings"]
            # Exactly what was sent is saved (roles come back super_admin first).
            assert all(saved[key] == value for key, value in body.items()), (body, saved)
            expected.update(body)
        # A refused body changes nothing; an accepted one changes only what it named.
        assert await _rules(admin) == expected, body
        clock.shift(timedelta(seconds=1))
    # The stored row always satisfies the rules the API promises.
    final = await _rules(admin)
    assert final["opening_time"] < final["closing_time"]
    assert final["walk_in_cutoff_mins"] < final["slot_duration_mins"]
    assert final["id_approver_roles"][0] == "super_admin"


# --- Hours, slot length and cutoffs together ---------------------------------------------------


async def test_the_whole_day_is_allowed_and_midnight_closing_is_not(
    admin: httpx.AsyncClient,
) -> None:
    resp = await admin.patch(SETTINGS, json={"opening_time": "00:00", "closing_time": "23:59"})
    assert resp.status_code == 200, resp.text

    resp = await admin.patch(SETTINGS, json={"closing_time": "00:00"})
    assert _field_errors(resp) == {
        "opening_time": "Opening time must be before closing time.",
        "closing_time": "Opening time must be before closing time.",
    }


async def test_a_booking_may_fill_the_day_exactly_but_not_one_minute_more(
    admin: httpx.AsyncClient,
) -> None:
    exact = await admin.patch(
        SETTINGS, json={"opening_time": "08:00", "closing_time": "12:00", "slot_duration_mins": 240}
    )
    assert exact.status_code == 200, exact.text

    resp = await admin.patch(SETTINGS, json={"closing_time": "11:59"})
    assert _field_errors(resp) == {
        "slot_duration_mins": "A booking can't last longer than the courts are open (239 minutes)."
    }


async def test_one_minute_is_written_as_one_minute(admin: httpx.AsyncClient) -> None:
    resp = await admin.patch(SETTINGS, json={"closing_time": "08:01"})
    assert _field_errors(resp) == {
        "slot_duration_mins": "A booking can't last longer than the courts are open (1 minute)."
    }

    # With no late booking cutoff, 08:00-20:01 ends with a 1-minute game.
    saved = await admin.patch(SETTINGS, json={"closing_time": "20:01", "walk_in_cutoff_mins": 0})
    assert saved.status_code == 200, saved.text
    assert saved.json()["warnings"] == [
        "With these values, no-shows for the shorter last game of the day (1 minute) "
        "can only be marked after it ends."
    ]


async def test_the_walk_in_cutoff_must_stay_below_the_slot_length_from_either_side(
    admin: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    assert (await admin.patch(SETTINGS, json={"walk_in_cutoff_mins": 59})).status_code == 200
    # Shortening bookings to the stored cutoff breaks the rule on the cutoff's field.
    resp = await admin.patch(SETTINGS, json={"slot_duration_mins": 55})
    assert _field_errors(resp) == {
        "walk_in_cutoff_mins": (
            "The late booking cutoff must be shorter than a booking (55 minutes)."
        )
    }
    # Both together in one request is fine when the result is valid.
    both = await admin.patch(SETTINGS, json={"slot_duration_mins": 30, "walk_in_cutoff_mins": 29})
    assert both.status_code == 200, both.text


async def test_a_leftover_shorter_than_the_cutoff_gives_no_final_slot_on_the_next_request(
    admin: httpx.AsyncClient, db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await make_venue(db_session, capacity=1)
    # 08:10-20:00 in 60-minute slots leaves 50 minutes; a 55-minute cutoff drops that leftover.
    resp = await admin.patch(SETTINGS, json={"opening_time": "08:10", "walk_in_cutoff_mins": 55})
    assert resp.status_code == 200, resp.text

    student = client_as(await make_student(db_session))
    grid = (await student.get(SLOTS, params={"sport_id": venue.sport_id})).json()
    slots = grid["venues"][0]["slots"]
    assert slots[-1]["end"] == "2026-12-14T19:10:00+05:30"


# --- The next request sees the new values --------------------------------------------------------


async def test_a_new_walk_in_cutoff_applies_to_the_next_booking(
    admin: httpx.AsyncClient, db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await make_venue(db_session, capacity=2)
    first = client_as(await make_student(db_session))
    second = client_as(await make_student(db_session))
    running = {
        "venue_id": venue.id,
        "start_time": at(14).isoformat(),
        "end_time": at(15).isoformat(),
    }
    # 40 minutes of 14:00-15:00 are left: bookable with the default 15-minute cutoff.
    assert (await first.post(BOOKINGS, json=running)).status_code == 201

    saved = await admin.patch(SETTINGS, json={"walk_in_cutoff_mins": 45})
    assert saved.status_code == 200, saved.text

    resp = await second.post(BOOKINGS, json=running)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error_code"] == "INVALID_WINDOW"
    grid = (await second.get(SLOTS, params={"sport_id": venue.sport_id})).json()
    (slot,) = [s for s in grid["venues"][0]["slots"] if s["start"] == at(14).isoformat()]
    assert slot["state"] == "past"


async def test_a_new_no_show_wait_applies_to_the_next_roster(
    admin: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    venue = await make_venue(db_session, capacity=1)
    params: dict[str, str | int] = {"venue_id": venue.id, "start": at(14).isoformat()}

    before = await admin.get(ROSTER, params=params)
    assert before.status_code == 200, before.text
    assert before.json()["no_show_allowed_from"] == at(14, 10).isoformat()

    saved = await admin.patch(SETTINGS, json={"no_show_after_mins": 25})
    assert saved.status_code == 200, saved.text

    after = await admin.get(ROSTER, params=params)
    assert after.json()["no_show_allowed_from"] == at(14, 25).isoformat()


async def test_a_higher_daily_quota_applies_to_the_next_booking(
    admin: httpx.AsyncClient, db_session: AsyncSession, client_as: ClientAs
) -> None:
    venue = await make_venue(db_session, capacity=1)
    student = client_as(await make_student(db_session))

    def window(hour: int) -> dict[str, Any]:
        return {
            "venue_id": venue.id,
            "start_time": at(hour).isoformat(),
            "end_time": at(hour + 1).isoformat(),
        }

    assert (await student.post(BOOKINGS, json=window(16))).status_code == 201
    refused = await student.post(BOOKINGS, json=window(17))
    assert (refused.status_code, refused.json()["error_code"]) == (409, "QUOTA_EXCEEDED")

    assert (await admin.patch(SETTINGS, json={"default_daily_quota": 2})).status_code == 200

    assert (await student.post(BOOKINGS, json=window(17))).status_code == 201


# --- Time edges of the "bookings keep their original times" warning ------------------------------


async def test_a_booking_that_ends_this_second_no_longer_counts(
    admin: httpx.AsyncClient, db_session: AsyncSession, clock: FrozenClock
) -> None:
    venue = await make_venue(db_session, capacity=1)
    await make_booking(db_session, await make_student(db_session), venue, at(15))  # ends 16:00
    await make_booking(db_session, await make_student(db_session), venue, at(16))  # 16:00-17:00
    clock.move_to(at(15, 59) + timedelta(seconds=59))
    warned = await admin.patch(SETTINGS, json={"closing_time": "21:00"})
    assert warned.status_code == 200, warned.text
    assert warned.json()["warnings"] == ["2 bookings later today keep their original times."]

    clock.move_to(at(16))
    resp = await admin.patch(SETTINGS, json={"closing_time": "20:00"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["warnings"] == ["1 booking later today keeps its original times."]


async def test_later_today_is_the_ist_date_not_the_utc_one(
    admin: httpx.AsyncClient, db_session: AsyncSession, clock: FrozenClock
) -> None:
    """01:30 IST on 15 Dec is still 14 Dec in UTC: a 10:00 booking that day is "later today"."""
    await admin.patch(SETTINGS, json={"advance_booking_days": 1})
    venue = await make_venue(db_session, capacity=1)
    tomorrow_ten = datetime(2026, 12, 15, 10, tzinfo=IST)
    await make_booking(db_session, await make_student(db_session), venue, tomorrow_ten)
    clock.move_to(datetime(2026, 12, 15, 1, 30, tzinfo=IST))

    resp = await admin.patch(SETTINGS, json={"opening_time": "08:30"})

    assert resp.status_code == 200, resp.text
    assert resp.json()["warnings"] == ["1 booking later today keeps its original times."]


# --- Who may call it, and how ------------------------------------------------------------------


@pytest.mark.parametrize("method", ["PUT", "POST", "DELETE"])
async def test_other_methods_are_not_allowed(
    admin: httpx.AsyncClient, db_session: AsyncSession, method: str
) -> None:
    resp = await admin.request(method, SETTINGS, json={"opening_time": "09:00"})

    assert resp.status_code == 405
    await _assert_untouched(admin, db_session)


@pytest.mark.parametrize("origin", ["https://evil.example", "null", ""])
async def test_a_foreign_origin_is_refused_even_with_the_csrf_token(
    admin: httpx.AsyncClient, db_session: AsyncSession, origin: str
) -> None:
    resp = await admin.patch(SETTINGS, json={"opening_time": "09:00"}, headers={"Origin": origin})

    assert (resp.status_code, resp.json()["error_code"]) == (403, "CSRF_FAILED")
    await _assert_untouched(admin, db_session)


async def test_a_csrf_token_from_another_session_is_refused(
    admin: httpx.AsyncClient,
    db_session: AsyncSession,
    client_as: ClientAs,
) -> None:
    other = client_as(await make_staff(db_session, role=Role.SUPER_ADMIN))
    admin.headers["X-CSRF-Token"] = other.headers["X-CSRF-Token"]

    resp = await admin.patch(SETTINGS, json={"opening_time": "09:00"})

    assert (resp.status_code, resp.json()["error_code"]) == (403, "CSRF_FAILED")
    await _assert_untouched(other, db_session)


async def test_signed_out_patch_is_unauthenticated_and_changes_nothing(
    super_admin: User,
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    client_as: ClientAs,
    test_config: AppConfig,
) -> None:
    resp = await client.patch(
        SETTINGS,
        json={"opening_time": "09:00", "unknown": 1},
        headers={"Origin": test_config.CORS_ORIGINS[0]},
    )

    assert (resp.status_code, resp.json()["error_code"]) == (401, "UNAUTHENTICATED")
    await _assert_untouched(client_as(super_admin), db_session)


@pytest.mark.parametrize("role", [Role.RECEPTION_ADMIN, Role.VIEW_ONLY, Role.STUDENT])
async def test_a_refused_caller_learns_nothing_from_a_bad_body(
    super_admin: User, db_session: AsyncSession, client_as: ClientAs, role: Role
) -> None:
    """The role check runs before the body is looked at: no field_errors leak the rules."""
    caller = (
        await make_student(db_session)
        if role == Role.STUDENT
        else await make_staff(db_session, role=role)
    )

    resp = await client_as(caller).patch(SETTINGS, json={"opening_time": "8am", "unknown": 1})

    assert resp.status_code == 403
    assert "field_errors" not in resp.text
    assert "08:00" not in resp.text
    await _assert_untouched(client_as(super_admin), db_session)


async def test_a_super_admin_demoted_mid_session_is_refused_on_the_next_request(
    super_admin: User, admin: httpx.AsyncClient, db_session: AsyncSession, client_as: ClientAs
) -> None:
    other = await make_staff(db_session, role=Role.SUPER_ADMIN)
    other_client = client_as(other)
    assert (await other_client.get(SETTINGS)).status_code == 200

    other.role = Role.VIEW_ONLY
    await db_session.flush()

    resp = await other_client.patch(SETTINGS, json={"opening_time": "09:00"})
    assert (resp.status_code, resp.json()["error_code"]) == (403, "FORBIDDEN_ROLE")
    await _assert_untouched(admin, db_session)


async def test_saves_and_reads_are_never_cached(admin: httpx.AsyncClient) -> None:
    ok = await admin.patch(SETTINGS, json={"opening_time": "09:00"})
    read = await admin.get(SETTINGS)

    for resp in (ok, read):
        assert resp.headers["cache-control"] == "no-store"
