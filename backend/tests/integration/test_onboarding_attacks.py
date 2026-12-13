"""Adversarial inputs for ``POST /api/v1/me/onboarding``: form fields, files and states.

Every attack that the endpoint already withstands is pinned here as a regression test; the
happy paths and documented refusals live in ``test_onboarding_upload.py``.
"""

from collections.abc import AsyncIterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import me as me_api
from app.core.config import AppConfig
from app.core.errors import ApiError, ErrorCode
from app.core.time import now_utc, today_ist
from app.models.enums import VerificationStatus
from app.models.program import Program
from app.services import onboarding as onboarding_service
from app.services.id_card_images import MAX_FILE_BYTES
from app.storage.id_cards import write_id_card
from tests import imaging
from tests.conftest import ClientAs, FreezeTime, MakeUser, make_test_config

pytestmark = pytest.mark.db

PATH = "/api/v1/me/onboarding"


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
    await db_session.execute(text("INSERT INTO system_settings (id) VALUES (1)"))


@pytest.fixture
async def program(db_session: AsyncSession) -> Program:
    program = Program(name="BTech", duration_years=4)
    db_session.add(program)
    await db_session.flush()
    return program


def stored_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file())


def fields(program: Program, **overrides: str) -> dict[str, str]:
    values = {
        "program_id": str(program.id),
        "admission_year": str(today_ist().year - 1),
        "consent": "true",
    }
    values.update(overrides)
    return values


def photos() -> dict[str, tuple[str, bytes, str]]:
    return {
        "front_image": ("front.jpg", imaging.encode((64, 48), "JPEG"), "image/jpeg"),
        "back_image": ("back.png", imaging.encode((64, 48), "PNG"), "image/png"),
    }


def assert_error(resp: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert resp.status_code == status, resp.text
    body: dict[str, Any] = resp.json()
    assert body["error_code"] == code
    return body


# --- Integer fields ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "2147483648",  # one past PostgreSQL INTEGER
        "99999999999999999999",  # past BIGINT
        "9" * 5000,  # past Python's int-from-str digit limit
        "-1",
        "0",
    ],
)
async def test_an_out_of_range_program_id_is_invalid_onboarding_not_a_500(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path, value: str
) -> None:
    client = client_as(await make_user())
    resp = await client.post(PATH, data=fields(program, program_id=value), files=photos())
    body = assert_error(resp, 400, "INVALID_ONBOARDING")
    assert body["message"] == "Choose your programme from the list."
    assert stored_files(storage) == []


@pytest.mark.parametrize("value", ["9" * 5000, "99999999999999999999"])
async def test_an_out_of_range_admission_year_is_invalid_onboarding_not_a_500(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path, value: str
) -> None:
    client = client_as(await make_user())
    resp = await client.post(PATH, data=fields(program, admission_year=value), files=photos())
    body = assert_error(resp, 400, "INVALID_ONBOARDING")
    assert body["message"] == "Choose the year you joined AU."
    assert stored_files(storage) == []


@pytest.mark.parametrize(
    "value", ["1e3", "+1", "\u0661", "\uff11", "1.0", "", "   ", "1 1", "0x1", "true", "1\x00"]
)
async def test_a_program_id_that_is_not_plain_digits_is_refused(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path, value: str
) -> None:
    client = client_as(await make_user())
    resp = await client.post(PATH, data=fields(program, program_id=value), files=photos())
    assert_error(resp, 400, "INVALID_ONBOARDING")
    assert stored_files(storage) == []


async def test_whitespace_around_the_numbers_is_accepted(
    make_user: MakeUser, client_as: ClientAs, program: Program
) -> None:
    client = client_as(await make_user())
    data = fields(program, program_id=f"  {program.id}\t", admission_year=f" {today_ist().year} ")
    resp = await client.post(PATH, data=data, files=photos())
    assert resp.status_code == 200, resp.text
    assert resp.json()["program"]["id"] == program.id


@pytest.mark.parametrize("value", ["TRUE", "True", "1", "yes", "on", " true", "true ", "tru"])
async def test_consent_must_be_exactly_lowercase_true(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path, value: str
) -> None:
    client = client_as(await make_user())
    resp = await client.post(PATH, data=fields(program, consent=value), files=photos())
    body = assert_error(resp, 400, "INVALID_ONBOARDING")
    assert body["message"] == "Please tick the box to agree to us keeping your photos."
    assert stored_files(storage) == []


# --- Form shape ---------------------------------------------------------------------------------


async def test_a_repeated_field_uses_the_last_value(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    data = {
        "program_id": str(program.id),
        "admission_year": str(today_ist().year),
        "consent": ["true", "false"],
    }
    resp = await client.post(PATH, data=data, files=photos())
    assert_error(resp, 400, "INVALID_ONBOARDING")
    assert stored_files(storage) == []


async def test_three_files_are_refused_even_with_a_duplicate_name(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    files = list(photos().items())
    files.append(("front_image", ("again.jpg", imaging.encode((8, 8), "JPEG"), "image/jpeg")))
    resp = await client.post(PATH, data=fields(program), files=files)
    assert_error(resp, 400, "INVALID_ONBOARDING")
    assert stored_files(storage) == []


async def test_two_fronts_and_no_back_is_a_missing_back(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    front = photos()["front_image"]
    resp = await client.post(
        PATH, data=fields(program), files=[("front_image", front), ("front_image", front)]
    )
    body = assert_error(resp, 400, "INVALID_ID_CARD_FILE")
    assert body["message"] == "The back photo is missing. Please choose one."
    assert stored_files(storage) == []


async def test_a_number_sent_as_a_file_is_refused(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    data = fields(program)
    del data["program_id"]
    files = {"program_id": ("id.txt", str(program.id).encode(), "text/plain"), **photos()}
    resp = await client.post(PATH, data=data, files=files)
    assert resp.status_code == 400  # a third file, or an unreadable programme
    assert stored_files(storage) == []


async def test_a_field_over_the_part_limit_is_an_unreadable_form(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    data = fields(program, consent="true" + " " * (1024 * 1024))
    resp = await client.post(PATH, data=data, files=photos())
    body = assert_error(resp, 400, "INVALID_ONBOARDING")
    assert body["message"] == "We couldn't read that form. Please try again."
    assert stored_files(storage) == []


@pytest.mark.parametrize(
    ("content_type", "content"),
    [
        ("application/json", b'{"program_id": 1, "consent": true}'),
        ("application/x-www-form-urlencoded", b"program_id=1&consent=true"),
        ("text/plain", b"hello"),
    ],
)
async def test_a_body_that_is_not_multipart_has_no_photos(
    make_user: MakeUser,
    client_as: ClientAs,
    storage: Path,
    content_type: str,
    content: bytes,
) -> None:
    client = client_as(await make_user())
    resp = await client.post(PATH, content=content, headers={"Content-Type": content_type})
    body = assert_error(resp, 400, "INVALID_ID_CARD_FILE")
    assert body["message"] == "The front photo is missing. Please choose one."
    assert stored_files(storage) == []


@pytest.mark.parametrize(
    ("content_type", "content"),
    [
        ("multipart/form-data", b"--x\r\n"),  # no boundary parameter
        ("multipart/form-data; boundary=abc", b"--abc\r\nContent-Disposition: nonsense\r\n\r\n"),
        ("multipart/form-data; boundary=abc", b"\xff\xfe\x00garbage"),
    ],
)
async def test_a_broken_multipart_body_is_an_unreadable_form(
    make_user: MakeUser,
    client_as: ClientAs,
    storage: Path,
    content_type: str,
    content: bytes,
) -> None:
    client = client_as(await make_user())
    resp = await client.post(PATH, content=content, headers={"Content-Type": content_type})
    assert resp.status_code == 400, resp.text
    assert resp.json()["error_code"] in ("INVALID_ONBOARDING", "INVALID_ID_CARD_FILE")
    assert stored_files(storage) == []


@pytest.mark.parametrize("name", ["\x00.jpg", "名前.jpg", "a" * 900, "..\\..\\x.jpg", "x\r\ny"])
async def test_odd_file_names_are_ignored(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path, name: str
) -> None:
    client = client_as(await make_user())
    files = photos()
    files["front_image"] = (name, files["front_image"][1], "application/octet-stream")
    resp = await client.post(PATH, data=fields(program), files=files)
    assert resp.status_code == 200, resp.text
    assert len(stored_files(storage)) == 2


async def test_an_empty_file_name_is_a_missing_photo(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    # Browsers send filename="" for a file input left empty; it arrives as a text field.
    client = client_as(await make_user())
    files = photos()
    files["front_image"] = ("", files["front_image"][1], "image/jpeg")
    resp = await client.post(PATH, data=fields(program), files=files)
    body = assert_error(resp, 400, "INVALID_ID_CARD_FILE")
    assert body["message"] == "The front photo is missing. Please choose one."
    assert stored_files(storage) == []


async def test_a_huge_part_header_is_an_unreadable_form(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    client = client_as(await make_user())
    files = photos()
    files["front_image"] = ("a" * 20_000, files["front_image"][1], "image/jpeg")
    resp = await client.post(PATH, data=fields(program), files=files)
    assert resp.status_code == 400, resp.text
    assert stored_files(storage) == []


async def test_two_photos_of_exactly_5_mib_are_accepted(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    def padded(fmt: str) -> bytes:
        small = imaging.encode((16, 16), fmt)
        return small + b"\x00" * (MAX_FILE_BYTES - len(small))

    client = client_as(await make_user())
    files = {
        "front_image": ("f.png", padded("PNG"), "image/png"),
        "back_image": ("b.jpg", padded("JPEG"), "image/jpeg"),
    }
    resp = await client.post(PATH, data=fields(program), files=files)
    assert resp.status_code == 200, resp.text
    assert all(p.stat().st_size < MAX_FILE_BYTES for p in stored_files(storage))


@pytest.mark.parametrize("method", ["GET", "PUT", "PATCH", "DELETE"])
async def test_other_methods_are_not_allowed(
    make_user: MakeUser, client_as: ClientAs, method: str
) -> None:
    resp = await client_as(await make_user()).request(method, PATH)
    assert resp.status_code == 405


# --- Caller state -------------------------------------------------------------------------------


async def test_an_expired_student_with_photos_replaces_them_and_keeps_the_old_date(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
) -> None:
    old = [write_id_card(b"old", storage) for _ in range(2)]
    lapsed = today_ist() - timedelta(days=40)
    student = await make_user(
        verification_status=VerificationStatus.EXPIRED,
        verified_until=lapsed,
        program_id=program.id,
        admission_year=today_ist().year - 2,
        id_card_front_path=old[0],
        id_card_back_path=old[1],
        id_card_uploaded_at=now_utc() - timedelta(days=200),
        id_card_consent_at=now_utc() - timedelta(days=200),
    )

    resp = await client_as(student).post(PATH, data=fields(program), files=photos())

    assert resp.status_code == 200, resp.text
    assert resp.json()["verification_status"] == "PENDING"
    await db_session.refresh(student)
    assert student.verified_until == lapsed
    assert not any((storage / rel).exists() for rel in old)
    assert {p.relative_to(storage).as_posix() for p in stored_files(storage)} == {
        student.id_card_front_path,
        student.id_card_back_path,
    }


@pytest.mark.parametrize(
    ("instant", "allowed"),
    [
        ("2026-12-11T23:59:59+05:30", False),  # verified_until is still today in IST
        ("2026-12-12T00:00:00+05:30", True),  # IST midnight: the approval has lapsed
        ("2026-12-11T18:30:00+00:00", True),  # the same instant written in UTC
    ],
)
async def test_an_approval_lapses_for_upload_at_ist_midnight(
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
    frozen_time: FreezeTime,
    instant: str,
    allowed: bool,
) -> None:
    frozen_time(instant)
    student = await make_user(
        verification_status=VerificationStatus.APPROVED, verified_until=date(2026, 12, 11)
    )

    resp = await client_as(student).post(PATH, data=fields(program), files=photos())

    if allowed:
        assert resp.status_code == 200, resp.text
    else:
        assert_error(resp, 400, "INVALID_ONBOARDING")
        assert stored_files(storage) == []


async def test_a_deleted_account_cannot_upload(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
    program: Program,
    storage: Path,
) -> None:
    student = await make_user()
    client = client_as(student)
    await db_session.delete(student)
    await db_session.flush()

    resp = await client.post(PATH, data=fields(program), files=photos())

    assert resp.status_code == 401
    assert stored_files(storage) == []


# --- Failures inside the service --------------------------------------------------------------


async def test_a_failed_second_write_removes_the_first_file(
    db_session: AsyncSession,
    make_user: MakeUser,
    program: Program,
    storage: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    student = await make_user()
    calls = 0
    real_write = write_id_card

    def flaky(data: bytes, root: Path) -> str:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("disk full")
        return real_write(data, root)

    monkeypatch.setattr("app.services.onboarding.write_id_card", flaky)

    with pytest.raises(OSError, match="disk full"):
        await onboarding_service.submit_onboarding(
            db_session,
            student,
            storage_root=storage,
            program_id=program.id,
            admission_year=today_ist().year,
            consent=True,
            front=imaging.encode((32, 32), "JPEG"),
            back=imaging.encode((32, 32), "PNG"),
        )

    assert calls == 2
    assert stored_files(storage) == []


async def test_a_student_promoted_to_staff_meanwhile_is_refused_without_a_constraint_error(
    db_session: AsyncSession, make_user: MakeUser, program: Program, storage: Path
) -> None:
    student = await make_user()  # the in-memory copy stays a PENDING student
    await db_session.execute(
        text(
            "UPDATE users SET role = 'reception_admin', verification_status = 'APPROVED', "
            "verified_until = NULL WHERE id = :id"
        ),
        {"id": student.id},
    )

    with pytest.raises(ApiError) as excinfo:
        await onboarding_service.submit_onboarding(
            db_session,
            student,
            storage_root=storage,
            program_id=program.id,
            admission_year=today_ist().year,
            consent=True,
            front=imaging.encode((32, 32), "JPEG"),
            back=imaging.encode((32, 32), "PNG"),
        )

    assert (excinfo.value.status_code, excinfo.value.error_code) == (
        400,
        ErrorCode.INVALID_ONBOARDING,
    )
    assert stored_files(storage) == []


async def test_an_account_deleted_during_the_upload_is_401_and_leaves_no_files(
    db_session: AsyncSession, make_user: MakeUser, program: Program, storage: Path
) -> None:
    student = await make_user()  # the caller's copy, loaded before the row went away
    await db_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": student.id})

    with pytest.raises(ApiError) as excinfo:
        await onboarding_service.submit_onboarding(
            db_session,
            student,
            storage_root=storage,
            program_id=program.id,
            admission_year=today_ist().year,
            consent=True,
            front=imaging.encode((32, 32), "JPEG"),
            back=imaging.encode((32, 32), "PNG"),
        )

    assert (excinfo.value.status_code, excinfo.value.error_code) == (
        401,
        ErrorCode.UNAUTHENTICATED,
    )
    assert stored_files(storage) == []


# --- Body size ----------------------------------------------------------------------------------


def _multipart(program: Program, front: bytes) -> tuple[bytes, str]:
    request = httpx.Request(
        "POST",
        "http://testserver" + PATH,
        data=fields(program),
        files={
            "front_image": ("f.png", front, "image/png"),
            "back_image": ("b.png", imaging.encode((8, 8), "PNG"), "image/png"),
        },
    )
    return request.read(), request.headers["content-type"]


async def test_a_declared_length_one_byte_over_the_limit_is_refused_before_parsing(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    body, content_type = _multipart(program, imaging.encode((8, 8), "PNG"))
    over = str(me_api.MAX_BODY_BYTES + 1)
    resp = await client_as(await make_user()).post(
        PATH, content=body, headers={"Content-Type": content_type, "Content-Length": over}
    )
    body_json = assert_error(resp, 400, "INVALID_ID_CARD_FILE")
    assert body_json["message"] == "Your photos are too big. Please use photos under 5 MB each."
    assert stored_files(storage) == []


async def test_a_chunked_body_without_a_length_still_hits_the_per_photo_limit(
    make_user: MakeUser, client_as: ClientAs, program: Program, storage: Path
) -> None:
    oversized = imaging.encode((8, 8), "PNG").ljust(MAX_FILE_BYTES + 512 * 1024, b"\x00")
    body, content_type = _multipart(program, oversized)

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(body), 256 * 1024):
            yield body[start : start + 256 * 1024]

    resp = await client_as(await make_user()).post(
        PATH, content=chunks(), headers={"Content-Type": content_type}
    )

    body_json = assert_error(resp, 400, "INVALID_ID_CARD_FILE")
    assert body_json["message"] == "The front photo is too big. Please use a photo under 5 MB."
    assert stored_files(storage) == []
