"""Attacks on ``GET /admin/users/{id}/id-card/{side}``: IDOR, traversal, odd sides and storage."""

import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.models.enums import Role, VerificationStatus
from app.models.user import User
from app.storage.id_cards import write_id_card
from tests import imaging
from tests.conftest import ClientAs, make_test_config
from tests.factories import make_settings, make_staff, make_student

pytestmark = pytest.mark.db

PHOTO_NOT_FOUND = {"error_code": "NOT_FOUND", "message": "We couldn't find that photo."}


@pytest.fixture
def storage(tmp_path: Path) -> Path:
    root = tmp_path / "id-cards"
    root.mkdir()
    return root


@pytest.fixture
def test_config(storage: Path) -> AppConfig:
    return make_test_config(ID_CARD_STORAGE_DIR=storage)


@pytest.fixture(autouse=True)
async def _default_settings(db_session: AsyncSession) -> None:
    await make_settings(db_session)


def url(user_id: uuid.UUID | str, side: str = "front") -> str:
    return f"/api/v1/admin/users/{user_id}/id-card/{side}"


async def student_with_photos(db: AsyncSession, storage: Path, **fields: Any) -> User:
    return await make_student(
        db,
        id_card_front_path=write_id_card(imaging.encode((32, 24), "WEBP"), storage),
        id_card_back_path=write_id_card(imaging.encode((24, 32), "WEBP"), storage),
        **fields,
    )


async def test_a_student_cannot_read_another_students_photos_or_records(
    db_session: AsyncSession, client_as: ClientAs, storage: Path
) -> None:
    victim = await student_with_photos(db_session, storage)
    attacker = await make_student(db_session)
    client = client_as(attacker)

    attempts = [
        await client.get(url(victim.id, "front")),
        await client.get(url(victim.id, "back")),
        await client.get(url(victim.id, "left")),
        await client.get(url(uuid.uuid4(), "front")),
        await client.get(f"/api/v1/admin/users/{victim.id}"),
        await client.get("/api/v1/admin/users", params={"q": victim.email}),
        await client.patch(f"/api/v1/admin/users/{victim.id}/status", json={"status": "APPROVED"}),
    ]

    for resp in attempts:
        # The same 403 whatever the target: nothing tells the attacker whether it exists.
        assert resp.status_code == 403, resp.text
        assert resp.json()["error_code"] == "FORBIDDEN"
        assert victim.email not in resp.text


@pytest.mark.parametrize(
    "side",
    [
        "%2e%2e",  # a literal ".." would be collapsed by the client before it is sent
        "front%00",
        "front.webp",
        "front ",
        "Front",
        "back%20",
        "both",
        "0",
        "%F0%9F%98%80",
    ],
)
async def test_any_other_side_is_the_photo_404(
    db_session: AsyncSession, client_as: ClientAs, storage: Path, side: str
) -> None:
    student = await student_with_photos(db_session, storage)
    admin = await make_staff(db_session)

    resp = await client_as(admin).get(url(student.id, side))

    assert resp.status_code == 404
    assert resp.json() == PHOTO_NOT_FOUND


@pytest.mark.parametrize(
    "suffix", ["..%2F..%2F..%2Fetc%2Fpasswd", "../../etc/passwd", "front/../../x", "front/"]
)
async def test_a_side_with_a_slash_never_reaches_the_storage(
    db_session: AsyncSession, client_as: ClientAs, storage: Path, suffix: str
) -> None:
    student = await student_with_photos(db_session, storage)
    admin = await make_staff(db_session)

    resp = await client_as(admin).get(f"/api/v1/admin/users/{student.id}/id-card/{suffix}")

    assert "root:" not in resp.text
    if resp.status_code == 307:  # Starlette's trailing-slash redirect, to the same route
        assert resp.headers["location"].endswith(f"/{student.id}/id-card/front")
        return
    assert resp.status_code in (404, 405), resp.text
    assert resp.headers["content-type"].startswith("application/json")


async def test_a_percent_encoded_side_is_the_same_photo(
    db_session: AsyncSession, client_as: ClientAs, storage: Path
) -> None:
    student = await student_with_photos(db_session, storage)
    admin = await make_staff(db_session)
    client = client_as(admin)

    plain = await client.get(url(student.id, "front"))
    encoded = await client.get(url(student.id, "fr%6Fnt"))

    assert plain.status_code == encoded.status_code == 200
    assert plain.content == encoded.content


@pytest.mark.parametrize(
    "status", [VerificationStatus.PENDING, VerificationStatus.REVOKED, VerificationStatus.EXPIRED]
)
async def test_photos_are_served_whatever_the_students_status(
    db_session: AsyncSession, client_as: ClientAs, storage: Path, status: VerificationStatus
) -> None:
    student = await student_with_photos(db_session, storage, status=status)
    admin = await make_staff(db_session, role=Role.RECEPTION_ADMIN)

    resp = await client_as(admin).get(url(student.id, "back"))

    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/webp"


async def test_a_directory_where_the_file_should_be_is_the_photo_404(
    db_session: AsyncSession, client_as: ClientAs, storage: Path
) -> None:
    student = await student_with_photos(db_session, storage)
    assert student.id_card_front_path is not None
    target = storage / student.id_card_front_path
    target.unlink()
    target.mkdir()
    admin = await make_staff(db_session)

    resp = await client_as(admin).get(url(student.id, "front"))

    assert resp.status_code == 404
    assert resp.json() == PHOTO_NOT_FOUND


async def test_an_empty_file_is_served_as_zero_bytes_not_an_error(
    db_session: AsyncSession, client_as: ClientAs, storage: Path
) -> None:
    student = await make_student(
        db_session,
        id_card_front_path=write_id_card(b"", storage),
        id_card_back_path=write_id_card(b"", storage),
    )
    admin = await make_staff(db_session)

    resp = await client_as(admin).get(url(student.id, "front"))

    assert resp.status_code == 200
    assert resp.content == b""
    assert resp.headers["content-length"] == "0"


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_the_photo_route_only_answers_get(
    db_session: AsyncSession, client_as: ClientAs, storage: Path, method: str
) -> None:
    student = await student_with_photos(db_session, storage)
    admin = await make_staff(db_session)

    resp = await client_as(admin).request(method, url(student.id, "front"))

    assert resp.status_code == 405
    assert (storage / str(student.id_card_front_path)).exists()


async def test_query_parameters_cannot_change_the_side(
    db_session: AsyncSession, client_as: ClientAs, storage: Path
) -> None:
    student = await student_with_photos(db_session, storage)
    admin = await make_staff(db_session)
    client = client_as(admin)

    front = await client.get(url(student.id, "front"))
    tricked = await client.get(url(student.id, "front"), params={"side": "back", "path": ".."})

    assert tricked.status_code == 200
    assert tricked.content == front.content
