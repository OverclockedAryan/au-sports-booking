"""POST /api/v1/me/onboarding against PostgreSQL and a temporary storage directory (#35).

Photos are built in memory (``tests/imaging.py``); the storage root is ``tmp_path``, so the tests
can assert exactly which files exist after each request.
"""

import io
import logging
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import AppConfig
from app.core.time import now_utc, today_ist
from app.models.enums import RejectionCode, Role, VerificationStatus
from app.models.program import Program
from app.models.user import User
from app.repositories import users as users_repo
from app.services import onboarding as onboarding_service
from app.services.id_card_images import MAX_FILE_BYTES
from app.services.verification import add_months
from app.storage.id_cards import is_valid_relative_path, write_id_card
from tests import imaging
from tests.conftest import ClientAs, MakeUser, make_test_config

pytestmark = pytest.mark.db

PATH = "/api/v1/me/onboarding"
ME_PATH = "/api/v1/me"
CSRF_FAILED = {"error_code": "CSRF_FAILED", "message": "Please refresh the page and try again."}


@pytest.fixture
def storage(tmp_path: Path) -> Path:
    root = tmp_path / "id-cards"
    root.mkdir()
    return root


@pytest.fixture
def test_config(storage: Path) -> AppConfig:
    """The app under test stores photos in this test's own directory."""
    return make_test_config(ID_CARD_STORAGE_DIR=storage)


@pytest.fixture(autouse=True)
async def _default_settings(db_session: AsyncSession) -> None:
    await db_session.execute(text("INSERT INTO system_settings (id) VALUES (1)"))


@pytest.fixture
async def program(db_session: AsyncSession) -> Program:
    program = Program(name="BTech")
    db_session.add(program)
    await db_session.flush()
    return program


def stored_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file())


def top_level_names(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def any_named(directory: Path, fragment: str) -> bool:
    return any(fragment in p.name for p in directory.rglob("*"))


def fields(program: Program, **overrides: str) -> dict[str, str]:
    values = {
        "program_id": str(program.id),
        "admission_year": str(today_ist().year - 1),
        "consent": "true",
    }
    values.update(overrides)
    return values


def photos(
    front: bytes | None = None,
    back: bytes | None = None,
    *,
    front_name: str = "front.jpg",
    front_type: str = "image/jpeg",
) -> dict[str, tuple[str, bytes, str]]:
    return {
        "front_image": (front_name, front or imaging.encode((640, 480), "JPEG"), front_type),
        "back_image": ("back.png", back or imaging.encode((640, 480), "PNG"), "image/png"),
    }


async def upload(
    client: httpx.AsyncClient,
    program: Program,
    files: dict[str, tuple[str, bytes, str]] | None = None,
    /,
    **overrides: str,
) -> httpx.Response:
    return await client.post(PATH, data=fields(program, **overrides), files=files or photos())


async def reload(session: AsyncSession, user: User) -> User:
    await session.refresh(user)
    return user


def assert_error(resp: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    body: dict[str, Any] = resp.json()
    assert body["error_code"] == code
    return body


# --- Happy paths -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("front", "back"),
    [
        (imaging.encode((800, 600), "JPEG"), imaging.encode((800, 600), "PNG")),
        (imaging.encode((800, 600), "WEBP"), imaging.heic()),
    ],
)
async def test_first_upload_stores_two_webp_files_and_queues_the_check(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
    front: bytes,
    back: bytes,
) -> None:
    student = await make_user()
    client = client_as(student)

    resp = await upload(client, program, photos(front, back))

    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["verification_status"] == "PENDING"
    assert body["onboarding_complete"] is True
    assert body["program"]["id"] == program.id
    assert body["id_card_uploaded_at"] is not None
    assert body["rejection"] is None
    assert "id_card_front_path" not in body
    assert body == (await client.get(ME_PATH)).json()

    row = await reload(db_session, student)
    assert row.verification_status == VerificationStatus.PENDING
    assert row.id_card_front_path and row.id_card_back_path
    assert row.id_card_front_path != row.id_card_back_path
    for rel in (row.id_card_front_path, row.id_card_back_path):
        assert is_valid_relative_path(rel)  # random name, never the user id or file name
        assert str(student.id) not in rel
        assert (storage / rel).is_file()
        with Image.open(storage / rel) as out:
            assert out.format == "WEBP"
            assert not {"exif", "icc_profile", "xmp"} & set(out.info)
    assert len(stored_files(storage)) == 2
    assert row.id_card_consent_at is not None
    assert row.id_card_uploaded_at is not None


async def test_the_filename_and_content_type_are_ignored(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
    tmp_path: Path,
) -> None:
    student = await make_user()
    traversal = photos(
        imaging.encode((100, 100), "PNG"),
        front_name="../../../evil.pdf",
        front_type="application/pdf",
    )

    resp = await upload(client_as(student), program, traversal)

    assert resp.status_code == 200, resp.text
    row = await reload(db_session, student)
    assert row.id_card_front_path is not None
    assert is_valid_relative_path(row.id_card_front_path)
    assert len(stored_files(storage)) == 2
    # Nothing was written next to, or above, the storage directory.
    assert top_level_names(tmp_path) == ["id-cards"]
    assert not any_named(tmp_path, "evil")


async def test_exif_gps_is_stripped_and_the_photo_is_upright(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
) -> None:
    student = await make_user()
    source = imaging.jpeg_with_gps_and_rotation((4000, 3000))

    resp = await upload(client_as(student), program, photos(front=source))

    assert resp.status_code == 200, resp.text
    row = await reload(db_session, student)
    assert row.id_card_front_path is not None
    data = (storage / row.id_card_front_path).read_bytes()
    assert imaging.GPS_MARKER not in data
    with Image.open(io.BytesIO(data)) as out:
        assert out.size == (1200, 1600)  # rotated upright, long edge 1600
        assert len(out.getexif()) == 0
        assert not {"exif", "icc_profile", "xmp"} & set(out.info)


@pytest.mark.parametrize("status", [VerificationStatus.PENDING, VerificationStatus.EXPIRED])
async def test_allowed_states_can_upload(
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    status: VerificationStatus,
) -> None:
    student = await make_user(verification_status=status)
    resp = await upload(client_as(student), program)
    assert resp.status_code == 200, resp.text
    assert resp.json()["verification_status"] == "PENDING"


async def test_an_effectively_expired_student_can_re_verify(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    # Stored APPROVED, but verified_until passed and the nightly job has not run yet (#37).
    student = await make_user(
        verification_status=VerificationStatus.APPROVED,
        verified_until=today_ist() - timedelta(days=1),
    )
    resp = await upload(client_as(student), program)
    assert resp.status_code == 200, resp.text
    row = await reload(db_session, student)
    assert row.verification_status == VerificationStatus.PENDING
    assert row.verified_until == today_ist() - timedelta(days=1)  # kept as history


async def test_an_expired_student_renews_and_a_reception_admin_approves_six_more_months(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    """ADR-012 renewal: EXPIRED -> re-upload -> PENDING -> re-approved for another 6 months."""
    student = await make_user(
        verification_status=VerificationStatus.EXPIRED,
        verified_until=today_ist() - timedelta(days=3),
    )
    reception = await make_user(role=Role.RECEPTION_ADMIN)

    renewed = await upload(client_as(student), program)
    approved = await client_as(reception).patch(
        f"/api/v1/admin/users/{student.id}/status",
        json={"status": "APPROVED", "expected_status": "PENDING"},
    )

    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["verification_status"] == "PENDING"
    assert approved.status_code == 200, approved.text
    assert approved.json()["verified_until"] == add_months(today_ist(), 6).isoformat()
    me = await client_as(student).get(ME_PATH)
    assert me.json()["verification_status"] == "APPROVED"
    row = await reload(db_session, student)
    assert row.approved_by == reception.id


async def test_re_upload_after_rejection_replaces_files_and_clears_the_rejection(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
) -> None:
    staff = await make_user(role=Role.RECEPTION_ADMIN)
    old_front = write_id_card(b"old-front", storage)
    old_back = write_id_card(b"old-back", storage)
    student = await make_user(
        verification_status=VerificationStatus.REVOKED,
        program_id=program.id,
        admission_year=today_ist().year - 1,
        id_card_front_path=old_front,
        id_card_back_path=old_back,
        id_card_uploaded_at=now_utc() - timedelta(days=3),
        id_card_consent_at=now_utc() - timedelta(days=3),
        rejection_code=RejectionCode.PHOTO_UNCLEAR,
        rejection_message="Blurry",
        rejected_at=now_utc() - timedelta(days=1),
        rejected_by=staff.id,
    )

    resp = await upload(client_as(student), program)

    assert resp.status_code == 200, resp.text
    assert resp.json()["rejection"] is None
    row = await reload(db_session, student)
    assert row.verification_status == VerificationStatus.PENDING
    assert (row.rejection_code, row.rejection_message) == (None, None)
    assert (row.rejected_at, row.rejected_by) == (None, None)
    assert {row.id_card_front_path, row.id_card_back_path}.isdisjoint({old_front, old_back})
    assert not (storage / old_front).exists()
    assert not (storage / old_back).exists()
    assert len(stored_files(storage)) == 2


async def test_pending_student_can_change_details_and_photos(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
) -> None:
    client = client_as(await make_user())
    assert (await upload(client, program)).status_code == 200
    first = stored_files(storage)
    assert (
        await upload(client, program, admission_year=str(today_ist().year - 2))
    ).status_code == 200
    second = stored_files(storage)
    assert len(first) == len(second) == 2
    assert set(first).isdisjoint(second)  # new random names every time


# --- Refused callers and details ---------------------------------------------------------------


async def test_approved_student_is_refused(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
) -> None:
    student = await make_user(verification_status=VerificationStatus.APPROVED)
    resp = await upload(client_as(student), program)
    body = assert_error(resp, 400, "INVALID_ONBOARDING")
    assert body["message"] == "Your ID is already approved."
    assert stored_files(storage) == []
    assert (await reload(db_session, student)).verification_status == VerificationStatus.APPROVED


@pytest.mark.parametrize("role", [Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY])
async def test_staff_are_refused(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path, role: Role
) -> None:
    resp = await upload(client_as(await make_user(role=role)), program)
    assert_error(resp, 403, "FORBIDDEN_ROLE")
    assert stored_files(storage) == []


async def test_signed_out_is_refused(client: httpx.AsyncClient, program: Program) -> None:
    resp = await client.post(PATH, data=fields(program), files=photos())
    assert resp.status_code in (401, 403)


async def test_missing_csrf_token_is_refused(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    resp = await client.post(
        PATH, data=fields(program), files=photos(), headers={"X-CSRF-Token": "forged.token"}
    )
    assert resp.status_code == 403
    assert resp.json() == CSRF_FAILED
    assert stored_files(storage) == []


async def test_wrong_origin_is_refused(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    resp = await client.post(
        PATH, data=fields(program), files=photos(), headers={"Origin": "https://evil.example"}
    )
    assert resp.status_code == 403
    assert stored_files(storage) == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"consent": "false"},
        {"consent": "True"},
        {"consent": ""},
        {"admission_year": "1900"},
        {"admission_year": "3000"},
        {"admission_year": "abc"},
        {"program_id": "999999"},
        {"program_id": "x"},
        # Beyond PostgreSQL's 4-byte integer: a 400, never a DataError (500).
        {"program_id": "2147483648"},
        {"program_id": "99999999999999999999"},
        # Longer than int() accepts by default (about 4,300 digits).
        {"program_id": "9" * 5000},
        {"admission_year": "9" * 5000},
    ],
)
async def test_bad_details_are_refused_and_nothing_is_written(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
    overrides: dict[str, str],
) -> None:
    student = await make_user()
    resp = await upload(client_as(student), program, **overrides)
    assert_error(resp, 400, "INVALID_ONBOARDING")
    assert stored_files(storage) == []
    row = await reload(db_session, student)
    assert row.id_card_front_path is None
    assert row.program_id is None


async def test_inactive_programme_is_refused(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
) -> None:
    program.is_active = False
    await db_session.flush()
    resp = await upload(client_as(await make_user()), program)
    assert_error(resp, 400, "INVALID_ONBOARDING")
    assert stored_files(storage) == []


async def test_missing_fields_are_refused(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    no_consent = fields(program)
    del no_consent["consent"]
    resp = await client.post(PATH, data=no_consent, files=photos())
    assert_error(resp, 400, "INVALID_ONBOARDING")
    assert stored_files(storage) == []


# --- Refused files -----------------------------------------------------------------------------

BAD_FILES: dict[str, Callable[[], bytes]] = {
    "too-big": lambda: imaging.encode((10, 10), "PNG").ljust(MAX_FILE_BYTES + 1, b"\x00"),
    "empty": lambda: b"",
    "gif": lambda: b"GIF89a" + b"\x00" * 100,
    "pdf-named-jpg": lambda: b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n",
    "truncated-jpeg": lambda: imaging.encode((800, 600), "JPEG")[:400],
    "declared-30000-png": lambda: imaging.png_declaring(30000, 30000),
    "just-over-pixel-limit": lambda: imaging.png_declaring(7100, 7100),
    "garbage-with-jpeg-magic": lambda: b"\xff\xd8\xff" + b"\x00" * 300,
}


NOT_AN_IMAGE = {"gif", "pdf-named-jpg"}  # refused by type, with the fixed message


@pytest.mark.parametrize("name", list(BAD_FILES))
@pytest.mark.parametrize("side", ["front", "back"])
async def test_bad_files_are_refused_naming_the_side_and_nothing_is_written(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
    name: str,
    side: str,
) -> None:
    student = await make_user()
    files = photos()
    files[f"{side}_image"] = ("photo.jpg", BAD_FILES[name](), "image/jpeg")

    resp = await upload(client_as(student), program, files)

    body = assert_error(resp, 400, "INVALID_ID_CARD_FILE")
    if name in NOT_AN_IMAGE:
        assert body["message"] == "Please send a JPEG, PNG, WebP or HEIC photo."
    else:
        assert f"The {side} photo" in body["message"]
    assert stored_files(storage) == []  # not even the good photo of the pair
    row = await reload(db_session, student)
    assert row.id_card_front_path is None
    assert row.verification_status == VerificationStatus.PENDING
    assert row.program_id is None


async def test_the_too_big_message_says_5_mb(
    make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    files = photos(back=BAD_FILES["too-big"]())
    resp = await upload(client_as(await make_user()), program, files)
    body = assert_error(resp, 400, "INVALID_ID_CARD_FILE")
    assert body["message"] == "The back photo is too big. Please use a photo under 5 MB."


async def test_a_missing_photo_is_refused(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    only_front = {"front_image": photos()["front_image"]}
    resp = await upload(client_as(await make_user()), program, only_front)
    body = assert_error(resp, 400, "INVALID_ID_CARD_FILE")
    assert "back photo" in body["message"]
    assert stored_files(storage) == []


async def test_a_photo_sent_as_a_text_field_is_refused(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    data = fields(program, front_image="not a file")
    resp = await client.post(PATH, data=data, files={"back_image": photos()["back_image"]})
    assert_error(resp, 400, "INVALID_ID_CARD_FILE")
    assert stored_files(storage) == []


async def test_more_than_two_files_are_refused(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    files = [(name, value) for name, value in photos().items()]
    files.append(("extra_image", ("e.jpg", imaging.encode((10, 10), "JPEG"), "image/jpeg")))
    resp = await client.post(PATH, data=fields(program), files=files)
    assert resp.status_code == 400
    assert stored_files(storage) == []


async def test_more_than_five_fields_are_refused(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    data = fields(program, extra1="1", extra2="2", extra3="3")
    resp = await client.post(PATH, data=data, files=photos())
    assert resp.status_code == 400
    assert stored_files(storage) == []


async def test_a_huge_declared_body_is_refused_early(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    resp = await client.post(
        PATH,
        data=fields(program),
        files=photos(),
        headers={"Content-Length": str(40 * 1024 * 1024)},
    )
    assert resp.status_code in (400, 413) or resp.status_code >= 400
    assert stored_files(storage) == []


# --- Failure handling and logging ----------------------------------------------------------------


async def test_a_database_failure_deletes_the_new_files_and_keeps_the_old_ones(
    db_session: AsyncSession,
    make_user: MakeUser,
    program: Program,
    storage: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_front = write_id_card(b"old-front", storage)
    old_back = write_id_card(b"old-back", storage)
    student = await make_user(
        program_id=program.id,
        admission_year=today_ist().year - 1,
        id_card_front_path=old_front,
        id_card_back_path=old_back,
        id_card_uploaded_at=now_utc(),
        id_card_consent_at=now_utc(),
    )
    await db_session.commit()  # the service rolls back only what happens after this point

    async def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("database went away")

    monkeypatch.setattr(users_repo, "replace_id_card", boom)

    with pytest.raises(RuntimeError, match="database went away"):
        await onboarding_service.submit_onboarding(
            db_session,
            student,
            storage_root=storage,
            program_id=program.id,
            admission_year=today_ist().year - 1,
            consent=True,
            front=imaging.encode((100, 100), "JPEG"),
            back=imaging.encode((100, 100), "PNG"),
        )

    assert sorted(p.name for p in stored_files(storage)) == sorted(
        [Path(old_front).name, Path(old_back).name]
    )
    row = await reload(db_session, student)
    assert (row.id_card_front_path, row.id_card_back_path) == (old_front, old_back)


async def test_a_failed_delete_of_old_files_does_not_fail_the_upload(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    old_front = write_id_card(b"old-front", storage)
    old_back = write_id_card(b"old-back", storage)
    student = await make_user(
        program_id=program.id,
        admission_year=today_ist().year - 1,
        id_card_front_path=old_front,
        id_card_back_path=old_back,
        id_card_uploaded_at=now_utc(),
        id_card_consent_at=now_utc(),
    )

    def fail(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "unlink", fail)
    with caplog.at_level(logging.WARNING):
        resp = await upload(client_as(student), program)

    assert resp.status_code == 200, resp.text
    assert (storage / old_front).exists()  # left for the orphan sweep
    assert any(r.levelno == logging.WARNING for r in caplog.records)


async def test_nothing_about_the_photos_is_logged(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    caplog: pytest.LogCaptureFixture,
) -> None:
    student = await make_user()
    source = imaging.jpeg_with_gps_and_rotation()
    files = photos(front=source, front_name="my-secret-id-card.jpg")
    caplog.clear()

    with caplog.at_level(logging.DEBUG):
        resp = await upload(client_as(student), program, files)
    assert resp.status_code == 200, resp.text
    row = await reload(db_session, student)

    logged = "\n".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    assert "my-secret-id-card" not in logged
    assert imaging.GPS_MARKER.decode() not in logged
    for rel in (row.id_card_front_path, row.id_card_back_path):
        assert rel is not None
        assert rel not in logged
        assert Path(rel).stem not in logged
    summary = [r for r in caplog.records if r.getMessage() == "ID card photos uploaded"]
    assert len(summary) == 1
    assert summary[0].__dict__["user_id"] == str(student.id)
    assert {"bytes_in", "bytes_out", "duration_ms"} <= set(summary[0].__dict__)
