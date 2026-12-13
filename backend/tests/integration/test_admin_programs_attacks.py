"""``/api/v1/admin/programs`` under attack (#67): refused callers, forged requests, bad input.

Every refusal must leave ``programs`` and ``audit_logs`` exactly as they were.
"""

from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.models import AuditLog, Program
from app.models.enums import Role
from app.services import programs as programs_service
from tests.conftest import ClientAs
from tests.factories import make_program, make_settings, make_staff, make_student

pytestmark = pytest.mark.db

PATH = "/api/v1/admin/programs"
JSON = {"Content-Type": "application/json"}


def _url(program: Program | int | str) -> str:
    return f"{PATH}/{program.id if isinstance(program, Program) else program}"


async def _rows(db: AsyncSession) -> list[tuple[int, str, bool]]:
    """Every programme as stored now (a column query, so no stale ORM state is read)."""
    stmt = select(Program.id, Program.name, Program.is_active).order_by(Program.id)
    return [(row.id, row.name, row.is_active) for row in await db.execute(stmt)]


async def _audit_count(db: AsyncSession) -> int:
    return (await db.scalar(select(func.count()).select_from(AuditLog))) or 0


@pytest.fixture(autouse=True)
async def _settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


# --- Refused callers ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "code"),
    [
        (Role.RECEPTION_ADMIN, "FORBIDDEN_ROLE"),
        (Role.VIEW_ONLY, "FORBIDDEN_ROLE"),
        (Role.STUDENT, "FORBIDDEN"),
    ],
)
async def test_only_super_admins_can_list_add_or_change_programmes(
    db_session: AsyncSession, client_as: ClientAs, role: Role, code: str
) -> None:
    program = await make_program(db_session, name="BTech")
    caller = (
        await make_student(db_session, program=program)
        if role == Role.STUDENT
        else await make_staff(db_session, role=role)
    )
    before = await _rows(db_session)
    client = client_as(caller)

    attempts = [
        await client.get(PATH),
        await client.post(PATH, json={"name": "BDes"}),
        await client.patch(_url(program), json={"name": "Hacked"}),
        await client.patch(_url(program), json={"is_active": False}),
        await client.patch(_url(program.id + 1), json={"is_active": False}),
    ]

    for resp in attempts:
        assert (resp.status_code, resp.json()["error_code"]) == (403, code), resp.text
        assert "BTech" not in resp.text
    assert await _rows(db_session) == before
    assert await _audit_count(db_session) == 0


async def test_without_a_session_every_route_is_401(
    db_session: AsyncSession, client: httpx.AsyncClient, test_config: AppConfig
) -> None:
    program = await make_program(db_session, name="BTech")
    before = await _rows(db_session)
    origin = {"Origin": test_config.CORS_ORIGINS[0]}

    attempts = [
        await client.get(PATH),
        await client.post(PATH, json={"name": "BDes"}, headers=origin),
        await client.patch(_url(program), json={"is_active": False}, headers=origin),
    ]

    for resp in attempts:
        assert (resp.status_code, resp.json()["error_code"]) == (401, "UNAUTHENTICATED")
        assert "BTech" not in resp.text
    assert await _rows(db_session) == before


async def test_a_super_admin_demoted_since_their_last_request_is_refused(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """The role is read from the database on every request, never from the session cookie."""
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BTech")
    client = client_as(admin)
    admin.role = Role.VIEW_ONLY
    await db_session.flush()

    resp = await client.patch(_url(program), json={"is_active": False})

    assert (resp.status_code, resp.json()["error_code"]) == (403, "FORBIDDEN_ROLE")
    assert await _rows(db_session) == [(program.id, "BTech", True)]


# --- Forged requests (CSRF + Origin) -----------------------------------------------------------


async def test_a_mutation_without_a_valid_csrf_token_or_origin_is_refused(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BTech")
    other_token = client_as(await make_staff(db_session)).headers["X-CSRF-Token"]
    client = client_as(admin)
    before = await _rows(db_session)

    for headers in (
        {"X-CSRF-Token": ""},
        {"X-CSRF-Token": other_token},
        {"X-CSRF-Token": "forged.token"},
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
    ):
        for resp in (
            await client.post(PATH, json={"name": "BDes"}, headers=headers),
            await client.patch(_url(program), json={"is_active": False}, headers=headers),
        ):
            assert (resp.status_code, resp.json()["error_code"]) == (403, "CSRF_FAILED")
    del client.headers["X-CSRF-Token"]
    resp = await client.post(PATH, json={"name": "BDes"})
    assert (resp.status_code, resp.json()["error_code"]) == (403, "CSRF_FAILED")
    assert await _rows(db_session) == before
    assert await _audit_count(db_session) == 0


# --- Malformed input ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": None},
        {"name": 123},
        {"name": True},
        {"name": ["BTech"]},
        {"name": {"en": "BTech"}},
        {"name": ""},
        {"name": " \t\n "},
        {"name": "B" * 81},
        {"name": "B" * 100_000},
        {"name": "BTech\x00"},
        {"name": "B\x07Tech"},
        {"name": "B\x1bTech"},
        {"name": "BTech", "is_active": None},
        {"name": "BTech", "is_active": "true"},
        {"name": "BTech", "is_active": 1},
        {"name": "BTech", "is_active": "yes"},
        {"name": "BTech", "duration_years": 4},
        {"name": "BTech", "id": 99},
        {"name": "BTech", "students_count": 0},
    ],
)
async def test_a_malformed_add_is_a_validation_error_and_writes_nothing(
    db_session: AsyncSession, client_as: ClientAs, body: dict[str, Any]
) -> None:
    admin = await make_staff(db_session)

    resp = await client_as(admin).post(PATH, json=body)

    assert (resp.status_code, resp.json()["error_code"]) == (422, "VALIDATION_ERROR"), resp.text
    assert "BTech" not in resp.text  # field errors never echo the input
    assert await _rows(db_session) == []
    assert await _audit_count(db_session) == 0


@pytest.mark.parametrize(
    "body",
    [
        {"name": None},
        {"is_active": None},
        {"name": None, "is_active": False},
        {"name": 1},
        {"name": ""},
        {"name": "M" * 81},
        {"name": "B\x00A"},
        {"is_active": "false"},
        {"is_active": 0},
        {"id": 2},
        {"is_active": False, "duration_years": 3},
        {"is_active": False, "students_count": 0},
    ],
)
async def test_a_malformed_change_is_a_validation_error_and_writes_nothing(
    db_session: AsyncSession, client_as: ClientAs, body: dict[str, Any]
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BA")

    resp = await client_as(admin).patch(_url(program), json=body)

    assert (resp.status_code, resp.json()["error_code"]) == (422, "VALIDATION_ERROR"), resp.text
    assert await _rows(db_session) == [(program.id, "BA", True)]
    assert await _audit_count(db_session) == 0


@pytest.mark.parametrize("content", [b"", b"null", b"[]", b'"BTech"', b"{bad json", b"\xff\xfe{}"])
async def test_a_body_that_is_not_an_object_is_a_validation_error(
    db_session: AsyncSession, client_as: ClientAs, content: bytes
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BA")
    client = client_as(admin)

    add = await client.post(PATH, content=content, headers=JSON)
    change = await client.patch(_url(program), content=content, headers=JSON)

    for resp in (add, change):
        assert (resp.status_code, resp.json()["error_code"]) == (422, "VALIDATION_ERROR")
    assert await _rows(db_session) == [(program.id, "BA", True)]
    assert await _audit_count(db_session) == 0


async def test_a_lone_surrogate_in_the_name_is_a_validation_error_not_a_500(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BA")
    client = client_as(admin)

    add = await client.post(PATH, content=b'{"name": "B\\ud800Tech"}', headers=JSON)
    change = await client.patch(_url(program), content=b'{"name": "\\udfffBA"}', headers=JSON)

    for resp in (add, change):
        assert (resp.status_code, resp.json()["error_code"]) == (422, "VALIDATION_ERROR")
    assert await _rows(db_session) == [(program.id, "BA", True)]


@pytest.mark.parametrize(
    ("path_id", "status"),
    [
        ("abc", 422),
        ("1.5", 422),
        ("1e3", 422),
        ("' OR 1=1 --", 422),
        ("%00", 422),
        (str(2**31), 422),
        (str(-(2**31) - 1), 422),
        (str(10**30), 422),
        (str(-(2**31)), 404),
    ],
)
async def test_an_id_postgresql_cannot_hold_is_422_never_a_500(
    db_session: AsyncSession, client_as: ClientAs, path_id: str, status: int
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BA")

    resp = await client_as(admin).patch(_url(path_id), json={"is_active": False})

    assert resp.status_code == status, resp.text
    assert await _rows(db_session) == [(program.id, "BA", True)]


@pytest.mark.parametrize(
    "name",
    [
        "'; DROP TABLE programs; --",
        "B%",
        "B_ech",
        "<script>alert(1)</script>",
        "Robert'); DELETE FROM users;--",
        "Life Sciences (Integrated MSc)",
    ],
)
async def test_names_are_stored_exactly_as_plain_text(
    db_session: AsyncSession, client_as: ClientAs, name: str
) -> None:
    """Bound parameters, and names are compared in Python, never with ``LIKE``: no wildcards."""
    admin = await make_staff(db_session)
    await make_program(db_session, name="BTech")
    client = client_as(admin)

    resp = await client.post(PATH, json={"name": name})

    assert resp.status_code == 201, resp.text
    assert resp.json()["name"] == name
    assert sorted(p["name"] for p in (await client.get(PATH)).json()) == sorted(["BTech", name])


async def test_the_method_not_offered_is_405_and_there_is_no_delete(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BA")
    client = client_as(admin)

    for resp in (
        await client.delete(_url(program)),
        await client.put(_url(program), json={"name": "BA", "is_active": False}),
        await client.delete(PATH),
    ):
        assert (resp.status_code, resp.json()["error_code"]) == (405, "METHOD_NOT_ALLOWED")
    assert await _rows(db_session) == [(program.id, "BA", True)]


# --- Invisible and look-alike names ------------------------------------------------------------


@pytest.mark.parametrize("name", ["\u200b", "\u200b\u3164\ufeff", "\u202eBTech", "B\u2067Tech"])
async def test_an_invisible_or_reordered_name_is_a_validation_error(
    db_session: AsyncSession, client_as: ClientAs, name: str
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="BA")
    client = client_as(admin)

    add = await client.post(PATH, json={"name": name})
    change = await client.patch(_url(program), json={"name": name})

    for resp in (add, change):
        assert (resp.status_code, resp.json()["error_code"]) == (422, "VALIDATION_ERROR")
    assert await _rows(db_session) == [(program.id, "BA", True)]
    assert await _audit_count(db_session) == 0


async def test_invisible_padding_is_trimmed_so_it_cannot_dodge_the_duplicate_check(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    btech = await make_program(db_session, name="BTech")
    imba = await make_program(db_session, name="IMBA")
    client = client_as(admin)

    add = await client.post(PATH, json={"name": "BTech\u200b"})
    rename = await client.patch(_url(imba), json={"name": "\ufeffbtech"})
    own = await client.patch(_url(btech), json={"name": "\u2060BTech\u200d"})

    for resp in (add, rename):
        assert (resp.status_code, resp.json()["error_code"]) == (409, "DUPLICATE_RESOURCE")
    # The same name with invisible padding is no change at all.
    assert own.status_code == 200, own.text
    assert own.json()["name"] == "BTech"
    assert await _rows(db_session) == [(btech.id, "BTech", True), (imba.id, "IMBA", True)]
    assert await _audit_count(db_session) == 0


async def test_a_decomposed_accent_is_stored_composed_and_clashes_with_the_composed_name(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    client = client_as(admin)

    created = await client.post(PATH, json={"name": "Cafe\u0301 Studies"})
    again = await client.post(PATH, json={"name": "Caf\u00e9 studies"})

    assert created.status_code == 201, created.text
    assert created.json()["name"] == "Caf\u00e9 Studies"
    assert (again.status_code, again.json()["error_code"]) == (409, "DUPLICATE_RESOURCE")
    assert [name for _, name, _ in await _rows(db_session)] == ["Caf\u00e9 Studies"]


@pytest.mark.parametrize(
    ("existing", "typed"),
    [
        ("BTech", "\uff22\uff34\uff45\uff43\uff48"),  # fullwidth letters
        ("B Tech", "B\u00a0Tech"),  # no-break space
        ("B Tech", "B\u2003Tech"),  # em space
        ("B Tech", "B  Tech"),  # a page shows two spaces as one
        ("BTech", "B\u200bTech"),  # zero-width space inside
        ("BTech", "B\u00adTech"),  # soft hyphen inside
        ("Fine Arts", "\ufb01ne arts"),  # "fi" ligature
        ("MSc II", "MSc \u2161"),  # Roman numeral two
        ("Stra\u00dfe Studies", "STRASSE STUDIES"),  # full case folding
        ("B\u0130o", "bi\u0307o"),  # dotted capital I folds to i + combining dot above
    ],
)
async def test_names_that_differ_only_in_unicode_form_spacing_or_invisible_marks_are_409(
    db_session: AsyncSession, client_as: ClientAs, existing: str, typed: str
) -> None:
    admin = await make_staff(db_session)
    taken = await make_program(db_session, name=existing)
    other = await make_program(db_session, name="Zoology")
    client = client_as(admin)

    add = await client.post(PATH, json={"name": typed})
    rename = await client.patch(_url(other), json={"name": typed})

    for resp in (add, rename):
        assert (resp.status_code, resp.json()["error_code"]) == (409, "DUPLICATE_RESOURCE")
        assert resp.json()["message"] == (
            f'There is already a programme called "{existing}". Pick a different name.'
        )
    assert await _rows(db_session) == [(taken.id, existing, True), (other.id, "Zoology", True)]
    assert await _audit_count(db_session) == 0


@pytest.mark.parametrize("typed", ["B\u0130O SCIENCES", "b\u0131o sciences"])
async def test_dotted_and_dotless_i_are_different_letters_whatever_the_database_locale(
    db_session: AsyncSession, client_as: ClientAs, typed: str
) -> None:
    """Names are compared by Unicode case folding in Python, never by the server's ``lower()``."""
    admin = await make_staff(db_session)
    await make_program(db_session, name="Bio Sciences")

    resp = await client_as(admin).post(PATH, json={"name": typed})

    assert resp.status_code == 201, resp.text
    assert resp.json()["name"] == typed


async def test_a_programme_may_change_the_spacing_or_form_of_its_own_name(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    admin = await make_staff(db_session)
    program = await make_program(db_session, name="B Tech")

    resp = await client_as(admin).patch(_url(program), json={"name": "B\u00a0TECH"})

    assert resp.status_code == 200, resp.text
    assert await _rows(db_session) == [(program.id, "B\u00a0TECH", True)]


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("\U0001f393" * 80, "\U0001f393" * 80),  # 80 characters outside the BMP (4 bytes each)
        ("\u200b" * 30 + "M" * 80 + "\ufeff" * 30, "M" * 80),  # invisible padding is not counted
        ("e\u0301" * 80, "\u00e9" * 80),  # 160 code points typed, 80 characters stored
        ("\ufdfa" * 80, "\ufdfa" * 80),  # NFKC would make this 1440 characters: stored as typed
    ],
)
async def test_the_80_character_limit_counts_the_stored_name(
    db_session: AsyncSession, client_as: ClientAs, typed: str, stored: str
) -> None:
    admin = await make_staff(db_session)
    client = client_as(admin)

    ok = await client.post(PATH, json={"name": typed})
    too_long = await client.post(PATH, json={"name": typed + stored[-1]})

    assert ok.status_code == 201, ok.text
    assert ok.json()["name"] == stored
    assert (too_long.status_code, too_long.json()["error_code"]) == (422, "VALIDATION_ERROR")
    assert [name for _, name, _ in await _rows(db_session)] == [stored]


async def test_a_turned_off_programme_keeps_its_name_taken(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    """It can be turned back on at any time, so its name is never free for another programme."""
    admin = await make_staff(db_session)
    hidden = await make_program(db_session, name="BArch", is_active=False)
    other = await make_program(db_session, name="BDes")
    client = client_as(admin)

    add = await client.post(PATH, json={"name": "barch"})
    rename = await client.patch(_url(other), json={"name": "BARCH"})
    back_on = await client.patch(_url(hidden), json={"is_active": True})

    for resp in (add, rename):
        assert (resp.status_code, resp.json()["error_code"]) == (409, "DUPLICATE_RESOURCE")
    assert back_on.status_code == 200, back_on.text
    assert await _rows(db_session) == [(hidden.id, "BArch", True), (other.id, "BDes", True)]
    assert await _audit_count(db_session) == 1


async def test_if_the_name_check_were_skipped_the_unique_constraint_still_answers_409(
    db_session: AsyncSession, client_as: ClientAs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``uq_programs_name`` is the backstop: an exact duplicate is a 409, never a 500."""

    async def no_check(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(programs_service, "_assert_name_free", no_check)
    admin = await make_staff(db_session)
    await make_program(db_session, name="BTech")
    other_id = (await make_program(db_session, name="IMBA")).id
    await db_session.commit()  # a savepoint: the rollbacks below keep this setup
    client = client_as(admin)

    add = await client.post(PATH, json={"name": "BTech"})
    # Requests share the test's session; after the expected IntegrityError it must be rolled
    # back (conftest). Each real request gets its own session.
    await db_session.rollback()
    rename = await client.patch(_url(other_id), json={"name": "BTech"})
    await db_session.rollback()

    for resp in (add, rename):
        assert resp.status_code == 409, resp.text
        assert resp.json() == {
            "error_code": "DUPLICATE_RESOURCE",
            "message": "That name is already used.",
        }
    assert sorted(name for _, name, _ in await _rows(db_session)) == ["BTech", "IMBA"]
    assert await _audit_count(db_session) == 0
