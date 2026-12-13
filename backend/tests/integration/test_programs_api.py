"""``GET /api/v1/programs`` (#34): the programme list for onboarding and ID-check corrections."""

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Program
from app.models.enums import Role, VerificationStatus
from app.repositories import programs as programs_repo
from app.services.programs import list_active_programs
from tests.conftest import ClientAs, MakeUser
from tests.factories import make_program, make_staff, make_student

pytestmark = pytest.mark.db

PATH = "/api/v1/programs"


async def test_lists_active_programmes_by_name(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    imba = await make_program(db_session, name="IMBA", duration_years=5)
    btech = await make_program(db_session, name="BTech")
    await make_program(db_session, name="BArch (closed)", is_active=False)
    student = await make_student(db_session, status=VerificationStatus.PENDING, with_id_card=False)

    resp = await client_as(student).get(PATH)

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "private, max-age=60"
    assert resp.json() == [
        {"id": btech.id, "name": "BTech", "duration_years": 4},
        {"id": imba.id, "name": "IMBA", "duration_years": 5},
    ]


async def test_no_programmes_is_an_empty_list(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    resp = await client_as(await make_staff(db_session)).get(PATH)

    assert resp.status_code == 200
    assert resp.json() == []


async def test_signed_out_caller_gets_401(
    db_session: AsyncSession, client: httpx.AsyncClient
) -> None:
    await make_program(db_session, name="BTech")

    resp = await client.get(PATH)

    assert resp.status_code == 401
    assert resp.json()["error_code"] == "UNAUTHENTICATED"
    assert "BTech" not in resp.text


async def test_service_returns_orm_rows(db_session: AsyncSession) -> None:
    program = await make_program(db_session, name="BSc")
    await make_program(db_session, name="BCom", is_active=False)

    programs = await list_active_programs(db_session)

    assert programs == [program]
    assert all(isinstance(row, Program) for row in programs)


@pytest.mark.parametrize(
    ("role", "status"),
    [
        (Role.STUDENT, VerificationStatus.PENDING),
        (Role.STUDENT, VerificationStatus.APPROVED),
        (Role.STUDENT, VerificationStatus.REVOKED),
        (Role.STUDENT, VerificationStatus.EXPIRED),
        (Role.SUPER_ADMIN, None),
        (Role.RECEPTION_ADMIN, None),
        (Role.VIEW_ONLY, None),
    ],
)
async def test_every_signed_in_role_and_status_gets_the_list(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    role: Role,
    status: VerificationStatus | None,
) -> None:
    btech = await make_program(db_session, name="BTech")
    user = await make_user(role=role, verification_status=status)

    resp = await client_as(user).get(PATH)

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "private, max-age=60"
    assert {"id": btech.id, "name": "BTech", "duration_years": 4} in resp.json()


async def test_each_item_has_only_id_name_and_duration(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_program(db_session, name="BTech")

    resp = await client_as(await make_staff(db_session)).get(PATH)

    assert all(set(item) == {"id", "name", "duration_years"} for item in resp.json())


async def test_query_parameters_cannot_reveal_inactive_programmes(
    db_session: AsyncSession, client_as: ClientAs
) -> None:
    await make_program(db_session, name="Closed", is_active=False)
    client = client_as(await make_staff(db_session))

    resp = await client.get(PATH, params={"is_active": "false", "include_inactive": "true"})

    assert resp.status_code == 200
    assert "Closed" not in resp.text


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_the_list_is_read_only(
    db_session: AsyncSession, client_as: ClientAs, method: str
) -> None:
    resp = await client_as(await make_staff(db_session)).request(method, PATH, json={"name": "X"})

    assert resp.status_code == 405


async def test_repository_get_finds_inactive_programmes_and_none_for_unknown(
    db_session: AsyncSession,
) -> None:
    closed = await make_program(db_session, name="Closed", is_active=False)

    assert await programs_repo.get(db_session, closed.id) is closed
    assert await programs_repo.get(db_session, 2_000_000_000) is None


async def test_names_with_unicode_round_trip(db_session: AsyncSession, client_as: ClientAs) -> None:
    program = await make_program(db_session, name="M.Des — डिज़ाइन")

    resp = await client_as(await make_staff(db_session)).get(PATH)

    assert {"id": program.id, "name": "M.Des — डिज़ाइन", "duration_years": 4} in resp.json()
