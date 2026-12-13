"""Adversarial inputs for the Activity log, ``GET /api/v1/admin/audit-logs`` (#71).

The documented behaviour is in ``test_admin_audit_logs.py``; this file pins what happens to
hostile or odd query strings (LIKE wildcards, backslashes, NUL, unicode, SQL, year bounds, huge or
repeated parameters), to odd immutable rows (unknown actions, secrets and ID photo paths in odd
places, deep, huge or non-object ``details``, odd target ids), to access and methods, and to the
cost of one page.
"""

import json
import logging
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuditLog, User
from app.models.enums import AuditAction, AuditTarget, Role
from app.services import audit_summaries
from app.services.activity_log import REDACTED
from tests.conftest import ClientAs
from tests.factories import (
    make_block,
    make_booking,
    make_program,
    make_settings,
    make_sport,
    make_staff,
    make_student,
    make_venue,
)

pytestmark = pytest.mark.db

PATH = "/api/v1/admin/audit-logs"
# 4:00 PM IST on 11 Dec 2026.
BASE = datetime(2026, 12, 11, 10, 30, tzinfo=UTC)
PHOTO_PATH = "3f/3f9c0a1b2c3d4e5f60718293a4b5c6d7.webp"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl"


async def _log(
    db: AsyncSession,
    *,
    action: str = AuditAction.SPORT_CREATED,
    target_type: str = AuditTarget.SPORT,
    target_id: object = 1,
    actor: User | None = None,
    details: Any = None,
    at: datetime = BASE,
) -> AuditLog:
    """An audit row written directly (an old or hand-written row; app code uses record_audit)."""
    row = AuditLog(
        actor_id=actor.id if actor is not None else None,
        action_type=str(action),
        target_type=str(target_type),
        target_id=str(target_id),
        details=details if details is not None else {},
        created_at=at,
    )
    db.add(row)
    await db.flush()
    return row


async def _get(client: httpx.AsyncClient, params: Any = None) -> httpx.Response:
    return await client.get(PATH, params=params)


def _ok(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _ids(response: httpx.Response) -> list[str]:
    return [item["id"] for item in _ok(response)["items"]]


def _assert_422(response: httpx.Response) -> None:
    assert response.status_code == 422, response.text
    assert response.json()["error_code"] == "VALIDATION_ERROR"


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


@pytest.fixture
async def admin(db_session: AsyncSession) -> User:
    return await make_staff(
        db_session, role=Role.SUPER_ADMIN, full_name="Sonia Mehta", email="sonia.m@ahduni.edu.in"
    )


# --- q: hostile search text ------------------------------------------------------------------


@pytest.mark.parametrize("q", ["a\x00", "\x00\x00", "ab\x00cd", "  \x00riya  "])
async def test_a_nul_in_the_search_is_a_validation_error_not_a_500(
    client_as: ClientAs, admin: User, q: str
) -> None:
    _assert_422(await _get(client_as(admin), {"q": q}))


async def test_like_wildcards_and_backslashes_match_only_themselves(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    names = {
        "percent": "Fifty 50% Off",
        "underscore": "Snake_Case",
        "backslash": "Back\\Slash",
        "double": "Two\\\\Slashes",
        "plain": "Fifty 500 Off SnakeXCase BackXSlash",
    }
    rows = {}
    for key, name in names.items():
        rows[key] = await _log(db_session, actor=await make_staff(db_session, full_name=name))
    client = client_as(admin)

    async def found(q: str) -> set[str]:
        return set(_ids(await _get(client, {"q": q})))

    def of(*keys: str) -> set[str]:
        return {str(rows[key].id) for key in keys}

    assert await found("0%") == of("percent")
    assert await found("e_c") == of("underscore")
    assert await found("k\\s") == of("backslash")
    assert await found("\\\\") == of("double")
    assert await found("o\\\\s") == of("double")
    assert await found("%%") == set()
    assert await found("__") == set()
    assert await found("%_%") == set()
    assert await found("\\%") == set()
    assert await found("\\_") == set()


@pytest.mark.parametrize(
    "q",
    [
        "' OR 1=1 --",
        "'; DROP TABLE audit_logs; --",
        '") OR ("1"="1',
        "riya' UNION SELECT id FROM users --",
        "$1",
        ":q",
        "%(q)s",
    ],
)
async def test_sql_in_the_search_is_matched_as_text(
    db_session: AsyncSession, client_as: ClientAs, admin: User, q: str
) -> None:
    await _log(db_session, actor=admin)

    body = _ok(await _get(client_as(admin), {"q": q}))

    assert (body["items"], body["total"]) == ([], 0)
    count = await db_session.scalar(select(func.count()).select_from(AuditLog))
    assert count == 1


@pytest.mark.parametrize(
    "q",
    ["", " ", "     ", "\t\n", "\u00a0", " a ", "\u00a0é\u00a0", "\u3000日\u3000", "x" * 101],
)
async def test_blank_one_character_and_overlong_searches_are_422(
    client_as: ClientAs, admin: User, q: str
) -> None:
    _assert_422(await _get(client_as(admin), {"q": q}))


async def test_two_unicode_characters_after_trimming_are_a_search(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    row = await _log(db_session, actor=await make_staff(db_session, full_name="日本 Tarō"))
    await _log(db_session, actor=admin)
    client = client_as(admin)

    assert _ids(await _get(client, {"q": "\u3000日本\u3000"})) == [str(row.id)]
    assert _ids(await _get(client, {"q": "TARŌ"})) == [str(row.id)]
    assert _ids(await _get(client, {"q": "é" * 100})) == []
    _assert_422(await _get(client, {"q": "é" * 101}))


async def test_the_search_text_is_a_bound_parameter_never_sql_text(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    await _log(db_session, actor=admin)
    q = "zz'marker\"--"

    with _statements(db_session) as statements:
        _ok(await _get(client_as(admin), {"q": q}))

    assert statements
    assert not any("marker" in sql for sql in statements)


# --- Dates -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"from_date": "0001-01-01"}, 1),
        ({"from_date": "0001-01-01", "to_date": "0001-01-01"}, 0),
        ({"to_date": "0001-01-01"}, 0),
        ({"from_date": "0001-01-02"}, 1),
        ({"from_date": "9999-12-31"}, 0),
        ({"from_date": "9999-12-31", "to_date": "9999-12-31"}, 0),
        ({"from_date": "0001-01-01", "to_date": "9999-12-31"}, 1),
    ],
)
async def test_the_first_and_last_representable_days_are_not_a_500(
    db_session: AsyncSession,
    client_as: ClientAs,
    admin: User,
    params: dict[str, str],
    expected: int,
) -> None:
    await _log(db_session, actor=admin)

    assert _ok(await _get(client_as(admin), params))["total"] == expected


async def test_ist_midnight_to_the_microsecond(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    # 18:30 UTC is midnight IST: the UTC date is the day before.
    last_of_10th = await _log(
        db_session, actor=admin, at=datetime(2026, 12, 10, 18, 29, 59, 999999, tzinfo=UTC)
    )
    first_of_11th = await _log(
        db_session, actor=admin, at=datetime(2026, 12, 10, 18, 30, tzinfo=UTC)
    )
    client = client_as(admin)

    assert _ids(await _get(client, {"from_date": "2026-12-11"})) == [str(first_of_11th.id)]
    assert _ids(await _get(client, {"to_date": "2026-12-10"})) == [str(last_of_10th.id)]
    utc_day = await _get(client, {"from_date": "2026-12-10", "to_date": "2026-12-10"})
    assert _ids(utc_day) == [str(last_of_10th.id)]


@pytest.mark.parametrize(
    "value",
    [
        "2026-02-30",
        "2026-13-01",
        "2026-00-10",
        "10000-01-01",
        "-0001-01-01",
        "0000-01-01",
        "2026-12-11T10:00:00",
        "2026-12-11 extra",
        "today",
        "",
        "2026-12-11\x00",
    ],
)
async def test_malformed_dates_are_422(client_as: ClientAs, admin: User, value: str) -> None:
    client = client_as(admin)

    _assert_422(await _get(client, {"from_date": value}))
    _assert_422(await _get(client, {"to_date": value}))


# --- Paging and parameters -------------------------------------------------------------------


async def test_the_last_allowed_page_is_empty_not_a_500(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    await _log(db_session, actor=admin)

    body = _ok(await _get(client_as(admin), {"page": 100_000, "page_size": 100}))

    assert (body["items"], body["total"], body["page"], body["page_size"]) == ([], 1, 100_000, 100)


@pytest.mark.parametrize(
    "params",
    [
        {"page": 100_001},
        {"page": 10**30},
        {"page": -1},
        {"page": "1.5"},
        {"page": "1e3"},
        {"page": "0x10"},
        {"page": ""},
        {"page": "NaN"},
        {"page_size": -5},
        {"page_size": 10**30},
        {"page_size": "all"},
        {"page_size": ""},
    ],
)
async def test_odd_paging_values_are_422(
    client_as: ClientAs, admin: User, params: dict[str, object]
) -> None:
    _assert_422(await _get(client_as(admin), params))


async def test_a_repeated_parameter_uses_its_last_value(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    created = await _log(db_session, actor=admin, action=AuditAction.SPORT_CREATED)
    updated = await _log(db_session, actor=admin, action=AuditAction.SPORT_UPDATED)
    client = client_as(admin)

    by_action = await _get(
        client, [("action_type", "SPORT_UPDATED"), ("action_type", "SPORT_CREATED")]
    )
    assert _ids(by_action) == [str(created.id)]
    by_page = _ok(await _get(client, [("page", "1"), ("page", "2"), ("page_size", "1")]))
    assert by_page["page"] == 2
    assert [item["id"] for item in by_page["items"]] in ([str(created.id)], [str(updated.id)])
    # A bad value repeated after a good one still fails validation.
    _assert_422(await _get(client, [("action_type", "SPORT_CREATED"), ("action_type", "NOPE")]))


async def test_unknown_parameters_are_ignored(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    row = await _log(db_session, actor=admin)

    response = await _get(
        client_as(admin), {"sort": "created_at asc", "limit": "1000000", "details": "1"}
    )

    assert _ids(response) == [str(row.id)]
    assert _ok(response)["page_size"] == 25


@pytest.mark.parametrize(
    "value",
    ["STAFF_ADDED ", " STAFF_ADDED", "staff_added", "Staff_Added", "", "' OR 1=1 --", "X" * 65],
)
async def test_action_types_outside_the_enum_are_422(
    client_as: ClientAs, admin: User, value: str
) -> None:
    _assert_422(await _get(client_as(admin), {"action_type": value}))


@pytest.mark.parametrize("value", ["USER", "user ", "", "court_v2", "users"])
async def test_target_types_outside_the_enum_are_422(
    client_as: ClientAs, admin: User, value: str
) -> None:
    _assert_422(await _get(client_as(admin), {"target_type": value}))


@pytest.mark.parametrize("value", ["", "a\x00", "\x00"])
async def test_an_empty_or_nul_target_id_is_422(
    client_as: ClientAs, admin: User, value: str
) -> None:
    _assert_422(await _get(client_as(admin), {"target_id": value}))


@pytest.mark.parametrize(
    "value",
    ["", "not-a-uuid", "00000000-0000-0000-0000-00000000000g", "\x00", "{}", "nil"],
)
async def test_a_malformed_actor_id_is_422(client_as: ClientAs, admin: User, value: str) -> None:
    _assert_422(await _get(client_as(admin), {"actor_id": value}))


async def test_an_unknown_actor_id_is_an_empty_page(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    await _log(db_session, actor=admin)

    body = _ok(await _get(client_as(admin), {"actor_id": str(uuid.uuid4())}))

    assert (body["items"], body["total"]) == ([], 0)


# --- Odd immutable rows ----------------------------------------------------------------------


async def test_actions_this_version_does_not_know_still_list_and_can_be_searched(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    odd = [
        "COURT_PAINTED",
        "x" * 64,
        "lower_case_action",
        "<script>alert(1)</script>",
        "ÉMOJI_🎾",
    ]
    for minute, action in enumerate(odd):
        await _log(
            db_session, actor=admin, action=action, target_id=7, at=BASE - timedelta(minutes=minute)
        )

    body = _ok(await _get(client_as(admin), {"q": "sonia"}))

    assert [item["action_type"] for item in body["items"]] == odd
    assert [item["summary"] for item in body["items"]] == [
        f"Sonia Mehta did {action} on sport 7" for action in odd
    ]
    _assert_422(await _get(client_as(admin), {"action_type": "COURT_PAINTED"}))


@pytest.mark.parametrize("details", [[], [1, {"target_label": "x"}], "text", 7, True, None])
async def test_details_that_are_not_an_object_list_as_empty(
    db_session: AsyncSession, client_as: ClientAs, admin: User, details: Any
) -> None:
    sport = await make_sport(db_session, name="Squash")
    # JSONB NOT NULL allows any JSON value; a JSON null is the jsonb 'null', not SQL NULL.
    await db_session.execute(
        text(
            "INSERT INTO audit_logs (actor_id, action_type, target_type, target_id, details) "
            "VALUES (:actor, 'SPORT_UPDATED', 'sport', :target, CAST(:details AS jsonb))"
        ),
        {"actor": admin.id, "target": str(sport.id), "details": json.dumps(details)},
    )

    item = _ok(await _get(client_as(admin)))["items"][0]

    assert item["details"] == {}
    assert item["target_label"] == "Squash"
    assert item["summary"] == "Sonia Mehta changed the sport Squash"
    assert _ok(await _get(client_as(admin), {"q": "squash"}))["total"] == 1


async def test_secrets_nested_in_lists_are_masked(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    await _log(
        db_session,
        actor=admin,
        details={
            "after": {
                "items": [[{"Password": "p"}, {"refresh_TOKEN": "t", "kept": "k"}], [JWT]],
                "headers": [{"Authorization": "Bearer x"}, {"X-CSRF-Token": "c"}],
            }
        },
    )

    item = _ok(await _get(client_as(admin)))["items"][0]

    assert item["details"] == {
        "after": {
            "items": [
                [{"Password": REDACTED}, {"refresh_TOKEN": REDACTED, "kept": "k"}],
                [REDACTED],
            ],
            "headers": [{"Authorization": REDACTED}, {"X-CSRF-Token": REDACTED}],
        }
    }


@pytest.mark.parametrize(
    "value",
    [
        f"deleted {PHOTO_PATH} and more",
        f"/data/id_cards/{PHOTO_PATH}",
        f"{PHOTO_PATH}\n",
        f"{PHOTO_PATH},{PHOTO_PATH}",
        f"file://{PHOTO_PATH}?x=1",
    ],
)
async def test_an_id_photo_path_inside_a_longer_string_is_masked(
    db_session: AsyncSession, client_as: ClientAs, admin: User, value: str
) -> None:
    await _log(db_session, actor=admin, details={"after": {"note": value}, "reason": value})

    response = await _get(client_as(admin))

    assert PHOTO_PATH not in response.text
    assert "3f9c0a1b2c3d4e5f60718293a4b5c6d7" not in response.text


async def test_an_id_photo_path_or_jwt_used_as_a_key_is_masked(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    await _log(
        db_session,
        actor=admin,
        details={"after": {"files": {PHOTO_PATH: "deleted"}}, JWT: "seen"},
    )

    response = await _get(client_as(admin))

    assert PHOTO_PATH not in response.text
    assert JWT not in response.text
    assert _ok(response)["items"][0]["details"]["after"]["files"] == {REDACTED: REDACTED}


async def test_a_label_stored_on_another_row_is_masked_and_must_be_text(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    gone_a, gone_b, gone_c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    for minute, (target, label) in enumerate(
        [(gone_a, f"photo {PHOTO_PATH}"), (gone_b, f"token {JWT}"), (gone_c, 12345)]
    ):
        await _log(
            db_session,
            actor=admin,
            action=AuditAction.STAFF_ADDED,
            target_type="user",
            target_id=target,
            at=BASE - timedelta(hours=1, minutes=minute),
        )
        await _log(
            db_session,
            actor=admin,
            action=AuditAction.STAFF_REMOVED,
            target_type="user",
            target_id=target,
            details={"target_label": label, "deleted": True},
            at=BASE - timedelta(minutes=minute),
        )

    response = await _get(client_as(admin), {"action_type": "STAFF_ADDED"})

    assert PHOTO_PATH not in response.text
    assert JWT not in response.text
    labels = [item["target_label"] for item in _ok(response)["items"]]
    assert labels == [f"photo {REDACTED}", f"token {REDACTED}", f"user {gone_c}"]


async def test_a_stored_label_that_is_not_text_is_ignored(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    sport = await make_sport(db_session, name="Squash")
    for minute, label in enumerate([123, {"a": 1}, ["x"], True, "   "]):
        await _log(
            db_session,
            actor=admin,
            action=AuditAction.SPORT_UPDATED,
            target_id=sport.id,
            details={"target_label": label},
            at=BASE - timedelta(minutes=minute),
        )

    items = _ok(await _get(client_as(admin)))["items"]

    assert {item["target_label"] for item in items} == {"Squash"}


@pytest.mark.parametrize("depth", [50, 200, 900])
async def test_deeply_nested_details_list_without_a_500(
    db_session: AsyncSession, client_as: ClientAs, admin: User, depth: int
) -> None:
    nested: Any = {"password": "p", "leaf": PHOTO_PATH}
    for _ in range(depth):
        nested = {"n": [nested]}
    await _log(db_session, actor=admin, details={"after": nested})

    response = await _get(client_as(admin))

    assert response.status_code == 200
    assert PHOTO_PATH not in response.text
    assert '"p"' not in response.text


async def test_huge_details_list_without_a_500(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    await _log(
        db_session,
        actor=admin,
        details={"after": {f"k{n}": "v" * 100 for n in range(5_000)}, "note": "x" * 1_000_000},
    )

    item = _ok(await _get(client_as(admin)))["items"][0]

    assert len(item["details"]["after"]) == 5_000
    assert item["summary"].startswith("Sonia Mehta added the sport")


async def test_a_template_that_raises_falls_back_for_that_row_only(
    db_session: AsyncSession,
    client_as: ClientAs,
    admin: User,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(ctx: audit_summaries.SummaryContext) -> str:
        raise KeyError(ctx.details["reason"])

    monkeypatch.setitem(audit_summaries.TEMPLATES, AuditAction.SPORT_UPDATED, broken)
    await _log(
        db_session,
        actor=admin,
        action=AuditAction.SPORT_UPDATED,
        target_id=3,
        details={"reason": "Riya Shah private note"},
        at=BASE,
    )
    await _log(db_session, actor=admin, target_id=4, at=BASE - timedelta(minutes=1))

    with caplog.at_level(logging.DEBUG):
        items = _ok(await _get(client_as(admin)))["items"]

    assert [item["summary"] for item in items] == [
        "Sonia Mehta did SPORT_UPDATED on sport 3",
        "Sonia Mehta added the sport sport 4",
    ]
    assert "KeyError" in caplog.text
    assert "Riya" not in caplog.text


@pytest.mark.parametrize(
    ("target_type", "target_id"),
    [
        ("venue", "0"),
        ("venue", "-1"),
        ("venue", "+5"),
        ("venue", " 5"),
        ("venue", "5.0"),
        ("venue", "1e3"),
        ("venue", "\u0665"),
        ("venue", "2147483648"),
        ("sport", "9" * 64),
        ("program", "0x10"),
        ("user", "{00000000-0000-0000-0000-000000000000}"),
        ("booking", "urn:uuid:00000000-0000-0000-0000-000000000000"),
        ("admin_block", "00000000000000000000000000000000"),
        ("block_series", "' OR 1=1 --"),
        ("system_settings", "2"),
        ("user", "é" * 64),
    ],
)
async def test_odd_target_ids_never_500(
    db_session: AsyncSession, client_as: ClientAs, admin: User, target_type: str, target_id: str
) -> None:
    await _log(db_session, actor=admin, target_type=target_type, target_id=target_id)
    client = client_as(admin)

    item = _ok(await _get(client))["items"][0]
    filtered = _ok(await _get(client, {"target_type": target_type, "target_id": target_id}))

    assert item["target_id"] == target_id
    assert item["summary"].strip()
    assert filtered["total"] == 1


async def test_only_the_canonical_text_of_an_id_names_its_target(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    # record_audit() writes str(id); the target_id filter and q compare that text exactly. A
    # hand-written "07" or upper-case UUID is another target_id: it must neither borrow the name
    # nor, on the same page, take the name away from the canonical row.
    sport = await make_sport(db_session, name="Squash")
    riya = await make_student(db_session, full_name="Riya Shah")
    padded, upper = f"0{sport.id}", str(riya.id).upper()
    rows = [
        ("sport", padded),
        ("user", upper),
        ("sport", str(sport.id)),
        ("user", str(riya.id)),
    ]
    for minute, (target_type, target_id) in enumerate(rows):
        await _log(
            db_session,
            actor=admin,
            target_type=target_type,
            target_id=target_id,
            at=BASE - timedelta(minutes=minute),
        )
    client = client_as(admin)

    page = _ok(await _get(client))["items"]
    alone_padded = _ok(await _get(client, {"target_id": padded}))["items"]
    alone_upper = _ok(await _get(client, {"target_id": upper}))["items"]

    assert [item["target_label"] for item in page] == [
        f"sport {padded}",
        f"user {upper}",
        "Squash",
        "Riya Shah",
    ]
    assert [item["target_label"] for item in alone_padded] == [f"sport {padded}"]
    assert [item["target_label"] for item in alone_upper] == [f"user {upper}"]
    assert _ok(await _get(client, {"q": "squash"}))["total"] == 1


async def test_an_actor_whose_name_is_blank_reads_as_their_email(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    blank = await make_staff(db_session, full_name="   ", email="blank.name@ahduni.edu.in")
    await _log(db_session, actor=blank)

    item = _ok(await _get(client_as(admin)))["items"][0]

    assert item["summary"].startswith("blank.name@ahduni.edu.in added the sport")


# --- Access and methods ----------------------------------------------------------------------


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_no_write_method_on_the_log(
    db_session: AsyncSession, client_as: ClientAs, admin: User, method: str
) -> None:
    row = await _log(db_session, actor=admin)
    client = client_as(admin)

    collection = await client.request(method, PATH, json={"action_type": "STAFF_ADDED"})
    one = await client.request(method, f"{PATH}/{row.id}", json={})

    assert collection.status_code == 405, collection.text
    assert one.status_code in {404, 405}, one.text
    count = await db_session.scalar(select(func.count()).select_from(AuditLog))
    assert count == 1


async def test_there_is_no_single_row_route(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    row = await _log(db_session, actor=admin)

    response = await client_as(admin).get(f"{PATH}/{row.id}")

    assert response.status_code in {404, 405}


@pytest.mark.parametrize("role", [Role.RECEPTION_ADMIN, Role.VIEW_ONLY])
async def test_other_staff_get_403_whatever_the_query(
    db_session: AsyncSession, client_as: ClientAs, role: Role
) -> None:
    user = await make_staff(db_session, role=role)

    for params in ({"q": "\x00"}, {"page": -1}, {"action_type": "NOPE"}, {"q": "riya"}):
        response = await _get(client_as(user), params)
        assert response.status_code == 403, (params, response.text)
        assert response.json()["error_code"] == "FORBIDDEN_ROLE"


async def test_a_student_gets_403_and_signed_out_gets_401_whatever_the_query(
    db_session: AsyncSession, client_as: ClientAs, client: httpx.AsyncClient
) -> None:
    student = await make_student(db_session)

    for params in ({"q": "\x00"}, {"page": -1}, {"q": "riya"}):
        as_student = await _get(client_as(student), params)
        signed_out = await _get(client, params)
        assert (as_student.status_code, as_student.json()["error_code"]) == (403, "FORBIDDEN")
        assert (signed_out.status_code, signed_out.json()["error_code"]) == (401, "UNAUTHENTICATED")


async def test_a_forged_session_cookie_is_401(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    await _log(db_session, actor=admin)
    client = client_as(admin)
    token = client.cookies.get("au_session")
    assert token is not None
    client.cookies.set("au_session", token[:-2] + "xx", domain="testserver.local")

    response = await _get(client)

    assert response.status_code == 401


async def test_a_demoted_super_admin_loses_the_log_at_once(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    client = client_as(admin)
    assert (await _get(client)).status_code == 200
    admin.role = Role.RECEPTION_ADMIN
    await db_session.flush()

    response = await _get(client)

    assert (response.status_code, response.json()["error_code"]) == (403, "FORBIDDEN_ROLE")


# --- Logs ------------------------------------------------------------------------------------


async def test_rejected_and_matched_search_text_and_details_never_reach_the_app_logs(
    db_session: AsyncSession,
    client_as: ClientAs,
    admin: User,
    caplog: pytest.LogCaptureFixture,
) -> None:
    riya = await make_student(db_session, full_name="Riya Shah")
    await _log(
        db_session,
        actor=admin,
        action=AuditAction.ID_REJECTED,
        target_type="user",
        target_id=riya.id,
        details={"reason_code": "OTHER", "reason": "Wrong card uploaded", "secret_note": "s3"},
    )
    client = client_as(admin)

    with caplog.at_level(logging.DEBUG):
        too_long = await _get(client, {"q": "Riya Shah " + "x" * 100})
        with_nul = await _get(client, {"q": "Riya\x00Shah"})
        ok = await _get(client, {"q": "Riya Shah", "target_id": "Wrong card"})
        page = await _get(client)

    assert (too_long.status_code, with_nul.status_code, ok.status_code) == (422, 422, 200)
    assert "Wrong card uploaded" in page.text
    logged = " ".join(
        f"{record.getMessage()} {record.__dict__}"
        for record in caplog.records
        if record.name.startswith("app")
    )
    assert "Riya" not in logged
    assert "Wrong card" not in logged
    assert "s3" not in logged


# --- Cost of one page ------------------------------------------------------------------------


@contextmanager
def _statements(db: AsyncSession) -> Iterator[list[str]]:
    sync_engine = db.bind.engine.sync_engine  # type: ignore[union-attr]
    seen: list[str] = []

    def record(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        seen.append(statement)

    event.listen(sync_engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(sync_engine, "before_cursor_execute", record)


_LOG_TABLES = ("audit_logs", "admin_blocks", "programs", "bookings", "venues", "sports")


def _log_reads(statements: list[str]) -> list[str]:
    """The statements the Activity log issued (not the session or auth lookups)."""
    return [sql for sql in statements if any(table in sql for table in _LOG_TABLES)]


async def test_one_page_costs_a_fixed_number_of_queries_whatever_its_rows(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    async def seed(count: int) -> None:
        for _ in range(count):
            riya = await make_student(db_session)
            sport = await make_sport(db_session)
            court = await make_venue(db_session, sport)
            booking = await make_booking(db_session, riya, court, BASE)
            block = await make_block(
                db_session, court, BASE, BASE + timedelta(hours=1), created_by=admin
            )
            group = uuid.uuid4()
            await make_block(
                db_session,
                court,
                BASE + timedelta(days=1),
                BASE + timedelta(days=1, hours=1),
                created_by=admin,
                recurrence_group_id=group,
            )
            programme = await make_program(db_session)
            for target_type, target_id in (
                ("user", riya.id),
                ("booking", booking.id),
                ("venue", court.id),
                ("sport", sport.id),
                ("program", programme.id),
                ("admin_block", block.id),
                ("block_series", group),
                ("system_settings", 1),
                ("user", uuid.uuid4()),
            ):
                await _log(db_session, actor=admin, target_type=target_type, target_id=target_id)

    client = client_as(admin)
    await seed(1)
    with _statements(db_session) as few:
        _ok(await _get(client, {"page_size": 100}))
    await seed(10)
    with _statements(db_session) as many:
        body = _ok(await _get(client, {"page_size": 100}))
    with _statements(db_session) as searched:
        _ok(await _get(client, {"page_size": 100, "q": "sonia"}))

    assert body["total"] == 99
    # count + page + one lookup per target type (7) + labels stored for deleted targets.
    assert len(_log_reads(few)) <= 10
    assert len(_log_reads(many)) == len(_log_reads(few))
    assert len(_log_reads(searched)) == len(_log_reads(many))
