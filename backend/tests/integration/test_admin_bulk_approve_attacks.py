"""Adversarial requests against ``POST /api/v1/admin/users/bulk-approve`` (#41).

Every attack here is a defence that holds: a hostile, oversized or confused body is a ``422``
before anything is locked, the permission and CSRF checks come first, a student the approver
did not see exactly is never approved, and no input ever reaches a ``500``.
"""

import random
import time
import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.models import AuditLog, EmailOutbox, User
from app.models.enums import Role, VerificationStatus
from tests.conftest import ClientAs, FreezeTime
from tests.factories import make_settings, make_staff, make_student

pytestmark = pytest.mark.db

S = VerificationStatus
URL = "/api/v1/admin/users/bulk-approve"
# The photos' upload time a test student gets (with microseconds, as PostgreSQL stores them).
UPLOADED = datetime(2026, 12, 12, 4, 30, 15, 123456, tzinfo=UTC)


def _entry(student: User, seen: datetime | str | None = None) -> dict[str, str]:
    value = seen if seen is not None else student.id_card_uploaded_at
    assert value is not None
    return {
        "user_id": str(student.id),
        "expected_id_card_uploaded_at": value if isinstance(value, str) else value.isoformat(),
    }


async def _changes(db: AsyncSession) -> tuple[int, int, int]:
    """Approved students, audit rows and outbox rows in the whole database."""
    approved = await db.scalar(
        select(func.count()).where(User.role == Role.STUDENT, User.approved_at.is_not(None))
    )
    audits = await db.scalar(select(func.count()).select_from(AuditLog))
    emails = await db.scalar(select(func.count()).select_from(EmailOutbox))
    return approved or 0, audits or 0, emails or 0


async def _waiting(db: AsyncSession, count: int = 1) -> list[User]:
    return [
        await make_student(db, status=S.PENDING, id_card_uploaded_at=UPLOADED) for _ in range(count)
    ]


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


# --- Who may call it -------------------------------------------------------------------------


async def test_signed_out_missing_token_and_foreign_origin_change_nothing(
    db_session: AsyncSession,
    client: httpx.AsyncClient,
    client_as: ClientAs,
    test_config: AppConfig,
) -> None:
    admin = await make_staff(db_session)
    [student] = await _waiting(db_session)
    body = {"students": [_entry(student)]}

    anonymous = await client.post(URL, json=body, headers={"Origin": test_config.CORS_ORIGINS[0]})
    no_token = client_as(admin)
    del no_token.headers["X-CSRF-Token"]
    missing = await no_token.post(URL, json=body)
    wrong_token = await client_as(admin).post(URL, json=body, headers={"X-CSRF-Token": "forged"})
    foreign = await client_as(admin).post(URL, json=body, headers={"Origin": "https://evil.test"})

    assert (anonymous.status_code, anonymous.json()["error_code"]) == (401, "UNAUTHENTICATED")
    for resp in (missing, wrong_token, foreign):
        assert (resp.status_code, resp.json()["error_code"]) == (403, "CSRF_FAILED"), resp.text
    assert await _changes(db_session) == (0, 0, 0)


@pytest.mark.parametrize("role", [Role.VIEW_ONLY, Role.STUDENT])
@pytest.mark.parametrize(
    "body",
    [
        {},
        {"students": []},
        {
            "students": [
                {"user_id": str(uuid.UUID(int=n)), "expected_id_card_uploaded_at": "x"}
                for n in range(1, 150)
            ]
        },
    ],
    ids=["empty", "no-students", "149-malformed"],
)
async def test_the_permission_is_checked_before_the_body(
    db_session: AsyncSession, client_as: ClientAs, role: Role, body: dict[str, Any]
) -> None:
    """A caller without ``REVIEW_IDS`` learns nothing about the body rules: always ``403``."""
    caller = (
        await make_student(db_session)
        if role == Role.STUDENT
        else await make_staff(db_session, role=role)
    )

    resp = await client_as(caller).post(URL, json=body)

    expected = "FORBIDDEN" if role == Role.STUDENT else "FORBIDDEN_ROLE"
    assert (resp.status_code, resp.json()["error_code"]) == (403, expected)


async def test_taking_reception_off_id_approver_roles_applies_to_the_next_request(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    reception = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    first, second, third = await _waiting(db_session, 3)
    same_cookie = client_as(reception)

    before = await same_cookie.post(URL, json={"students": [_entry(first)]})
    await make_settings(db_session, id_approver_roles=["super_admin"])
    refused = await same_cookie.post(URL, json={"students": [_entry(second)]})
    await make_settings(db_session, id_approver_roles=["super_admin", "reception_admin"])
    after = await same_cookie.post(URL, json={"students": [_entry(third)]})

    assert before.status_code == 200 and before.json()["approved_count"] == 1, before.text
    assert (refused.status_code, refused.json()["error_code"]) == (403, "FORBIDDEN_ROLE")
    assert after.status_code == 200 and after.json()["approved_count"] == 1, after.text
    await db_session.refresh(second)
    assert second.verification_status == S.PENDING
    assert second.approved_at is None


async def test_other_methods_on_the_bulk_path_never_approve(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    [student] = await _waiting(db_session)
    client = client_as(admin)
    body = {"students": [_entry(student)]}

    # ``GET /admin/users/{id}`` takes the path: "bulk-approve" is not a UUID, so 422.
    get = await client.get(URL)
    others = [await client.request(method, URL, json=body) for method in ("PUT", "DELETE")]
    patch = await client.patch(URL, json=body)

    assert (get.status_code, get.json()["error_code"]) == (422, "VALIDATION_ERROR")
    assert [resp.status_code for resp in others] == [405, 405]
    assert patch.status_code == 405
    assert await _changes(db_session) == (0, 0, 0)


# --- Hostile bodies --------------------------------------------------------------------------

_ID = str(uuid.UUID(int=7))
_SEEN = "2026-12-12T10:00:15.123456+05:30"


def _one(**entry: Any) -> dict[str, Any]:
    return {"students": [{"user_id": _ID, "expected_id_card_uploaded_at": _SEEN, **entry}]}


@pytest.mark.parametrize(
    "body",
    [
        [{"user_id": _ID, "expected_id_card_uploaded_at": _SEEN}],  # a list, not an object
        "students",
        None,
        {"students": {"0": {"user_id": _ID, "expected_id_card_uploaded_at": _SEEN}}},
        {"students": [[_ID, _SEEN]]},
        {"students": [None]},
        _one(user_id=1),
        _one(user_id=True),
        _one(user_id=None),
        _one(user_id=""),
        _one(user_id=_ID + "\u0000"),
        _one(user_id="0" * 10_000),
        _one(user_id="../" + _ID),
        _one(user_id=f"{_ID}' OR '1'='1"),
        _one(user_id="\uff10" * 8 + _ID[8:]),  # fullwidth digits
        _one(expected_id_card_uploaded_at=True),
        _one(expected_id_card_uploaded_at=""),
        _one(expected_id_card_uploaded_at="now"),
        _one(expected_id_card_uploaded_at=[_SEEN]),
        _one(expected_id_card_uploaded_at=_SEEN + "\u0000"),
        _one(expected_id_card_uploaded_at="2026-12-12T10:00:15+25:00"),
        _one(expected_id_card_uploaded_at="2026-02-30T10:00:15+05:30"),
        _one(expected_id_card_uploaded_at="10000-01-01T00:00:00+00:00"),
        {**_one(), "verified_until": True},
        {**_one(), "verified_until": "2027-01-01T10:30:00+05:30"},
        {**_one(), "verified_until": "\uff12\uff10\uff12\uff17-01-01"},  # fullwidth
        {**_one(), "verified_until": "2027-01-01\u0000"},
        {**_one(), "verified_until": "-2027-01-01"},
        {**_one(), "verified_until": ["2027-01-01"]},
        {**_one(), "batch_id": str(uuid.uuid4())},
        {**_one(), "actor_id": str(uuid.uuid4())},
    ],
)
async def test_a_hostile_body_is_422(
    db_session: AsyncSession, client_as: ClientAs, body: Any
) -> None:
    admin = await make_staff(db_session)

    resp = await client_as(admin).post(URL, json=body)

    assert resp.status_code == 422, resp.text
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    assert await _changes(db_session) == (0, 0, 0)


async def test_one_bad_entry_refuses_the_whole_batch(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    good, other = await _waiting(db_session, 2)
    bad = {"user_id": str(other.id), "expected_id_card_uploaded_at": "2026-12-12T10:00:15"}

    resp = await client_as(admin).post(URL, json={"students": [_entry(good), bad]})

    assert resp.status_code == 422, resp.text
    assert await _changes(db_session) == (0, 0, 0)


async def test_the_same_student_spelled_differently_is_listed_twice(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """Upper case and hyphen-less spellings parse to the same UUID, so it is a duplicate."""
    admin = await make_staff(db_session)
    [student] = await _waiting(db_session)
    seen = _entry(student)["expected_id_card_uploaded_at"]
    spellings = [str(student.id).upper(), student.id.hex]

    for spelling in spellings:
        resp = await client_as(admin).post(
            URL,
            json={
                "students": [
                    _entry(student),
                    {"user_id": spelling, "expected_id_card_uploaded_at": seen},
                ]
            },
        )
        assert resp.status_code == 422, resp.text
    assert await _changes(db_session) == (0, 0, 0)


async def test_a_huge_list_is_refused_fast_and_changes_nothing(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    students = await _waiting(db_session, 2)
    body = {
        "students": [_entry(s) for s in students]
        + [
            {"user_id": str(uuid.UUID(int=n)), "expected_id_card_uploaded_at": _SEEN}
            for n in range(1, 10_000)
        ]
    }

    started = time.perf_counter()
    resp = await client_as(admin).post(URL, json=body)
    elapsed = time.perf_counter() - started

    assert resp.status_code == 422, resp.text
    assert elapsed < 5, elapsed
    assert await _changes(db_session) == (0, 0, 0)


async def test_seeded_random_bodies_never_reach_a_500(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    students = await _waiting(db_session, 3)
    client = client_as(admin)
    rng = random.Random(41)  # noqa: S311 - seeded: the same bodies on every run
    values: list[Any] = [
        None,
        True,
        0,
        -1,
        2**63,
        1.5,
        "",
        "\u0000",
        "‮",
        "a" * 300,
        [],
        {},
        _SEEN,
        "2027-01-01",
        str(uuid.uuid4()),
        str(students[0].id),
    ]
    keys = ["user_id", "expected_id_card_uploaded_at", "verified_until", "students", "x"]

    for _ in range(60):
        entries: list[Any] = []
        for student in rng.sample(students, rng.randint(0, 3)):
            entry: dict[str, Any] = _entry(student)
            if rng.random() < 0.5:
                entry[rng.choice(keys)] = rng.choice(values)
            entries.append(entry)
        body: dict[str, Any] = {"students": entries}
        if rng.random() < 0.5:
            body["verified_until"] = rng.choice(values)
        resp = await client.post(URL, json=body)
        assert resp.status_code in {200, 400, 422}, (body, resp.text)
        assert "error_code" in resp.json() or "approved" in resp.json()


# --- Which photos were seen ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seen", "approved"),
    [
        (UPLOADED.isoformat(), True),
        (UPLOADED.isoformat().replace("+00:00", "Z"), True),
        (UPLOADED.astimezone(timezone(timedelta(hours=14))).isoformat(), True),
        (UPLOADED.astimezone(timezone(timedelta(hours=-12))).isoformat(), True),
        # The page shows the time with its microseconds; a rounded or shifted time is not
        # the same photos.
        (UPLOADED.replace(microsecond=0).isoformat(), False),
        ((UPLOADED + timedelta(microseconds=1)).isoformat(), False),
        ((UPLOADED - timedelta(days=1)).isoformat(), False),
    ],
)
async def test_the_photos_must_be_the_exact_ones_seen(
    db_session: AsyncSession, client_as: ClientAs, seen: str, approved: bool
) -> None:
    admin = await make_staff(db_session)
    [student] = await _waiting(db_session)

    resp = await client_as(admin).post(URL, json={"students": [_entry(student, seen)]})

    assert resp.status_code == 200, resp.text
    if approved:
        assert resp.json()["approved_count"] == 1
        return
    assert resp.json()["skipped"] == [{"id": str(student.id), "reason": "PHOTOS_CHANGED"}]
    assert await _changes(db_session) == (0, 0, 0)


async def test_a_student_who_never_sent_photos_is_never_approved(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """No photos means no ``id_card_uploaded_at``, so any claimed time is not what was seen."""
    admin = await make_staff(db_session)
    fresh = await make_student(db_session, status=S.PENDING, with_id_card=False)

    resp = await client_as(admin).post(URL, json={"students": [_entry(fresh, UPLOADED)]})

    assert resp.status_code == 200, resp.text
    assert resp.json()["skipped"] == [{"id": str(fresh.id), "reason": "PHOTOS_CHANGED"}]
    assert await _changes(db_session) == (0, 0, 0)


async def test_staff_of_every_kind_and_the_approver_are_not_found(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    staff = [
        admin,
        await make_staff(db_session),
        await make_staff(db_session, role=Role.RECEPTION_ADMIN),
        await make_staff(db_session, role=Role.VIEW_ONLY),
        await make_staff(db_session, role=Role.VIEW_ONLY, signed_in=False),
    ]
    body = {"students": [_entry(member, UPLOADED) for member in staff]}

    resp = await client_as(admin).post(URL, json=body)

    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "approved": [],
        "skipped": [{"id": str(member.id), "reason": "NOT_FOUND"} for member in staff],
        "approved_count": 0,
    }
    roles = [member.role for member in staff]
    for member in staff:
        await db_session.refresh(member)
    assert [member.role for member in staff] == roles
    assert await _changes(db_session) == (0, 0, 0)


async def test_skipped_items_carry_only_the_id_and_the_reason(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """Skipped students' names, emails or statuses never come back, whatever the reason."""
    admin = await make_staff(db_session)
    approved = await make_student(db_session, status=S.APPROVED)
    changed = (await _waiting(db_session))[0]
    unknown = uuid.uuid4()

    resp = await client_as(admin).post(
        URL,
        json={
            "students": [
                _entry(approved),
                _entry(changed, UPLOADED - timedelta(seconds=1)),
                {"user_id": str(unknown), "expected_id_card_uploaded_at": _SEEN},
            ]
        },
    )

    assert resp.status_code == 200, resp.text
    assert [set(item) for item in resp.json()["skipped"]] == [{"id", "reason"}] * 3
    assert approved.email not in resp.text and changed.email not in resp.text


# --- Time edges ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("instant", "until"),
    [
        ("2026-12-12T00:10:00+05:30", "2027-06-12"),  # still 11 Dec in UTC
        ("2026-12-11T23:59:59+05:30", "2027-06-11"),
        ("2026-08-31T23:59:00+05:30", "2027-02-28"),  # end-of-month clamp
        ("2027-08-31T10:00:00+05:30", "2028-02-29"),  # leap year
    ],
)
async def test_the_computed_date_starts_from_the_ist_day(
    db_session: AsyncSession,
    client_as: ClientAs,
    frozen_time: FreezeTime,
    instant: str,
    until: str,
) -> None:
    frozen_time(instant)
    admin = await make_staff(db_session)
    [student] = await _waiting(db_session)

    resp = await client_as(admin).post(URL, json={"students": [_entry(student)]})

    assert resp.status_code == 200, resp.text
    assert resp.json()["approved"][0]["verified_until"] == until
    assert resp.json()["approved"][0]["source"] == "validity_months"
