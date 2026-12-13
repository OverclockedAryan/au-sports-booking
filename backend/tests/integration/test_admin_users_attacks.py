"""Adversarial inputs for the ID checks API: ``GET /admin/users`` and ``GET /admin/users/{id}``.

The documented behaviour is in ``test_admin_users.py``; this file pins what happens to hostile or
odd query strings (LIKE wildcards, backslashes, NUL bytes, SQL, huge or repeated parameters).
"""

import uuid
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import VerificationStatus
from app.models.user import User
from tests.conftest import ClientAs
from tests.factories import make_settings, make_staff, make_student

pytestmark = pytest.mark.db

LIST_URL = "/api/v1/admin/users"
S = VerificationStatus


@pytest.fixture(autouse=True)
async def _default_settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


@pytest.fixture
def tag() -> str:
    return f"zq{uuid.uuid4().hex[:10]}"


@pytest.fixture
async def admin(db_session: AsyncSession) -> User:
    return await make_staff(db_session)


async def _get(client_as: ClientAs, viewer: User, **params: Any) -> dict[str, Any]:
    resp = await client_as(viewer).get(LIST_URL, params=params)
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


def _assert_validation_error(resp: Any) -> None:
    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"


# --- Search -------------------------------------------------------------------------------------


@pytest.mark.parametrize("q", ["a\x00", "\x00\x00", "ab\x00cd"])
async def test_a_nul_byte_in_the_search_is_a_validation_error_not_a_500(
    client_as: ClientAs, admin: User, q: str
) -> None:
    resp = await client_as(admin).get(LIST_URL, params={"q": q, "status": "ALL"})
    _assert_validation_error(resp)


async def test_backslashes_are_matched_literally(
    db_session: AsyncSession, client_as: ClientAs, admin: User, tag: str
) -> None:
    await make_student(db_session, status=S.PENDING, full_name=f"Back\\slash {tag}")
    await make_student(db_session, status=S.PENDING, full_name=f"Backxslash {tag}")
    await make_student(db_session, status=S.PENDING, full_name=f"Trailing {tag}\\")

    one = await _get(client_as, admin, q="k\\s", status="ALL")
    escaped_percent = await _get(client_as, admin, q=f"\\% {tag}", status="ALL")
    trailing = await _get(client_as, admin, q=f"{tag}\\", status="ALL")

    assert [i["full_name"] for i in one["items"] if tag in i["full_name"]] == [f"Back\\slash {tag}"]
    assert escaped_percent["items"] == []
    assert [i["full_name"] for i in trailing["items"]] == [f"Trailing {tag}\\"]


@pytest.mark.parametrize("q", ["__", "%_", "_%", "\\_", "[a]%", "%%%%"])
async def test_like_wildcards_never_match_everything(
    db_session: AsyncSession, client_as: ClientAs, admin: User, tag: str, q: str
) -> None:
    await make_student(db_session, status=S.PENDING, full_name=f"Plain {tag}")

    body = await _get(client_as, admin, q=q, status="ALL")

    for item in body["items"]:
        assert q.lower() in f"{item['full_name']} {item['email']}".lower()


@pytest.mark.parametrize(
    "q", ["' OR '1'='1", "'; DROP TABLE users; --", '" OR 1=1 --', ") OR (1=1"]
)
async def test_sql_in_the_search_is_plain_text(
    db_session: AsyncSession, client_as: ClientAs, admin: User, tag: str, q: str
) -> None:
    await make_student(db_session, status=S.PENDING, full_name=f"Victim {tag}")

    body = await _get(client_as, admin, q=q, status="ALL")

    assert body["items"] == []
    assert body["total"] == 0
    # The table is still there.
    assert (await _get(client_as, admin, q=tag, status="ALL"))["total"] == 1


async def test_unicode_names_are_searchable_case_insensitively(
    db_session: AsyncSession, client_as: ClientAs, admin: User, tag: str
) -> None:
    await make_student(db_session, status=S.PENDING, full_name=f"आरव Ünal {tag}")

    devanagari = await _get(client_as, admin, q="आरव", status="ALL")
    folded = await _get(client_as, admin, q=f"ünal {tag}", status="ALL")

    assert f"आरव Ünal {tag}" in [i["full_name"] for i in devanagari["items"]]
    assert [i["full_name"] for i in folded["items"]] == [f"आरव Ünal {tag}"]


async def test_the_search_is_trimmed_before_matching(
    db_session: AsyncSession, client_as: ClientAs, admin: User, tag: str
) -> None:
    await make_student(db_session, status=S.PENDING, full_name=f"Spaced {tag}")

    body = await _get(client_as, admin, q=f"   {tag}\t", status="ALL")

    assert [i["full_name"] for i in body["items"]] == [f"Spaced {tag}"]


async def test_a_repeated_parameter_uses_one_value_and_never_fails(
    db_session: AsyncSession, client_as: ClientAs, admin: User, tag: str
) -> None:
    await make_student(db_session, status=S.PENDING, full_name=f"Twice {tag}")

    resp = await client_as(admin).get(f"{LIST_URL}?status=ALL&q=nomatchzz&q={tag}&page=1&page=1")

    assert resp.status_code == 200, resp.text
    assert [i["full_name"] for i in resp.json()["items"]] == [f"Twice {tag}"]


@pytest.mark.parametrize(
    "params",
    [
        {"page": 0},
        {"page": -1},
        {"page": 100_001},
        {"page": "1e3"},
        {"page": "\u0661"},  # ARABIC-INDIC DIGIT ONE
        {"page": 2**63},
        {"page_size": 0},
        {"page_size": 101},
        {"page_size": -5},
        {"page_size": "true"},
        {"expiring_within_days": 0, "status": "APPROVED"},
        {"expiring_within_days": 366, "status": "APPROVED"},
        {"expiring_within_days": -1, "status": "APPROVED"},
        {"expiring_within_days": "1.5", "status": "APPROVED"},
        {"expiring_within_days": 2**40, "status": "APPROVED"},
        {"status": "approved"},
        {"status": "DELETED"},
        {"status": ""},
        {"q": "x" * 101},
    ],
)
async def test_out_of_range_or_mistyped_parameters_are_validation_errors(
    client_as: ClientAs, admin: User, params: dict[str, Any]
) -> None:
    resp = await client_as(admin).get(LIST_URL, params=params)
    _assert_validation_error(resp)


async def test_the_largest_page_and_page_size_are_accepted(
    client_as: ClientAs, admin: User, tag: str
) -> None:
    body = await _get(client_as, admin, q=tag, page=100_000, page_size=100)

    assert body["items"] == []
    assert (body["page"], body["page_size"], body["total"]) == (100_000, 100, 0)


@pytest.mark.parametrize("days", [1, 365])
async def test_expiring_within_days_accepts_its_bounds(
    client_as: ClientAs, admin: User, tag: str, days: int
) -> None:
    body = await _get(client_as, admin, q=tag, status="APPROVED", expiring_within_days=days)
    assert body["items"] == []


async def test_unknown_query_parameters_are_ignored(
    client_as: ClientAs, admin: User, tag: str
) -> None:
    body = await _get(client_as, admin, q=tag, role="super_admin", sort="email; DROP")
    assert body["items"] == []


# --- Detail -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "user_id",
    ["not-a-uuid", "1", "00000000-0000-0000-0000-00000000000g", "%00", "..%2F..%2Fetc"],
)
async def test_a_malformed_id_is_never_looked_up(
    client_as: ClientAs, admin: User, user_id: str
) -> None:
    resp = await client_as(admin).get(f"{LIST_URL}/{user_id}")
    assert resp.status_code in (404, 422), resp.text
    assert resp.json()["error_code"] in ("NOT_FOUND", "VALIDATION_ERROR")


async def test_the_nil_uuid_and_the_callers_own_id_are_not_found(
    client_as: ClientAs, admin: User
) -> None:
    for user_id in (uuid.UUID(int=0), admin.id):
        resp = await client_as(admin).get(f"{LIST_URL}/{user_id}")
        assert resp.status_code == 404
        assert resp.json()["error_code"] == "NOT_FOUND"


async def test_the_detail_is_not_cacheable(
    db_session: AsyncSession, client_as: ClientAs, admin: User
) -> None:
    student = await make_student(db_session, status=S.PENDING)

    resp = await client_as(admin).get(f"{LIST_URL}/{student.id}")

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"


async def test_the_100_character_limit_applies_after_trimming(
    db_session: AsyncSession, client_as: ClientAs, admin: User, tag: str
) -> None:
    # api-design.md: "q (2-100 characters after trimming)".
    name = (tag * 10)[:100]
    await make_student(db_session, status=S.PENDING, full_name=name)

    padded = await client_as(admin).get(LIST_URL, params={"q": f"  {name}  ", "status": "ALL"})
    too_long = await client_as(admin).get(LIST_URL, params={"q": f" {name}x ", "status": "ALL"})

    assert padded.status_code == 200, padded.text
    assert [i["full_name"] for i in padded.json()["items"]] == [name]
    _assert_validation_error(too_long)
