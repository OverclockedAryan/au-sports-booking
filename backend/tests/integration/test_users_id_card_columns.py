"""users ID card columns: paired paths, consent, path format, types and downgrade (#19)."""

import asyncio
from typing import Any

import pytest
from alembic import command
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from app.core.time import now_utc
from app.models import Program, User
from app.models.enums import STAFF_ROLES, Role, VerificationStatus
from app.storage.id_cards import ID_CARD_PATH_PATTERN, is_valid_relative_path, new_relative_path
from tests.conftest import make_alembic_config
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db

FRONT = "3f/3f9c" + "0" * 26 + "e1.webp"
BACK = "a0/a0" + "1" * 30 + ".webp"
ID_CARD_COLUMNS = {
    "id_card_front_path",
    "id_card_back_path",
    "id_card_uploaded_at",
    "id_card_consent_at",
}
ID_CARD_CHECKS = {
    "ck_users_id_card_paths_together",
    "ck_users_id_card_requires_consent",
    "ck_users_id_card_path_format",
}


def _student(**fields: Any) -> User:
    return User(email="aarav@ahduni.edu.in", **fields)


# --- Photos are stored as a pair -----------------------------------------------------------


async def test_front_path_without_back_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_users_id_card_paths_together"):
        db_session.add(_student(id_card_front_path=FRONT, id_card_consent_at=now_utc()))


async def test_back_path_without_front_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_users_id_card_paths_together"):
        db_session.add(_student(id_card_back_path=BACK, id_card_consent_at=now_utc()))


# --- Only with recorded consent ------------------------------------------------------------


async def test_paths_without_consent_are_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_users_id_card_requires_consent"):
        db_session.add(_student(id_card_front_path=FRONT, id_card_back_path=BACK))


async def test_consent_without_paths_is_accepted(db_session: AsyncSession) -> None:
    db_session.add(_student(id_card_consent_at=now_utc()))
    await db_session.flush()


# --- Relative, random, WebP only -----------------------------------------------------------


@pytest.mark.parametrize("bad_path", ["/etc/passwd", "../x.webp", "ab/cd.png"])
@pytest.mark.parametrize("side", ["front", "back"])
async def test_bad_path_format_is_rejected(
    db_session: AsyncSession, side: str, bad_path: str
) -> None:
    paths = {"front": FRONT, "back": BACK} | {side: bad_path}

    async with expect_violation(db_session, "ck_users_id_card_path_format"):
        db_session.add(
            _student(
                id_card_front_path=paths["front"],
                id_card_back_path=paths["back"],
                id_card_consent_at=now_utc(),
            )
        )


@pytest.mark.parametrize(
    "path",
    [
        FRONT,
        "/etc/passwd",
        "../x.webp",
        "ab/cd.png",
        f"/{FRONT}",
        f"{FRONT}\n",
        FRONT.upper(),
        FRONT.replace("/", "\\"),
        FRONT.replace(".webp", ".jpg"),
        "3f/../" + FRONT.split("/")[1],
    ],
)
async def test_database_and_storage_agree_on_the_path_format(
    db_session: AsyncSession, path: str
) -> None:
    """ck_users_id_card_path_format accepts exactly the paths app.storage.id_cards accepts."""
    user = _student(id_card_front_path=path, id_card_back_path=BACK, id_card_consent_at=now_utc())
    if is_valid_relative_path(path):
        db_session.add(user)
        await db_session.flush()
    else:
        async with expect_violation(db_session, "ck_users_id_card_path_format"):
            db_session.add(user)


async def test_generated_paths_are_accepted(db_session: AsyncSession) -> None:
    db_session.add(
        _student(
            id_card_front_path=new_relative_path(),
            id_card_back_path=new_relative_path(),
            id_card_consent_at=now_utc(),
        )
    )
    await db_session.flush()


async def test_path_format_check_uses_the_storage_pattern(db_session: AsyncSession) -> None:
    definition = (
        await db_session.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'ck_users_id_card_path_format' "
                "AND conrelid = 'users'::regclass"
            )
        )
    ).scalar_one()

    # e.g. "CHECK ((((id_card_front_path IS NULL) OR (id_card_front_path ~ '^...$'::text)) ..."
    assert definition.count(f"'{ID_CARD_PATH_PATTERN}'") == 2


# --- Valid rows ----------------------------------------------------------------------------


async def test_valid_pair_with_consent_is_accepted(db_session: AsyncSession) -> None:
    program = Program(name="BTech", duration_years=4)
    db_session.add(program)
    await db_session.flush()
    consent = now_utc()
    db_session.add(
        _student(
            program_id=program.id,
            admission_year=2024,
            id_card_front_path=FRONT,
            id_card_back_path=BACK,
            id_card_uploaded_at=consent,
            id_card_consent_at=consent,
        )
    )
    await db_session.commit()
    db_session.expunge_all()

    user = (await db_session.execute(select(User))).scalar_one()
    assert user.id_card_front_path == FRONT
    assert user.id_card_back_path == BACK
    assert user.id_card_uploaded_at == consent
    assert user.id_card_consent_at == consent
    assert user.has_id_card
    assert user.onboarding_complete


async def test_new_student_has_no_id_card(db_session: AsyncSession) -> None:
    await db_session.execute(text("INSERT INTO users (email) VALUES ('aarav@ahduni.edu.in')"))

    user = (await db_session.execute(select(User))).scalar_one()
    assert user.id_card_front_path is None
    assert user.id_card_back_path is None
    assert user.id_card_uploaded_at is None
    assert user.id_card_consent_at is None
    assert not user.onboarding_complete


@pytest.mark.parametrize("role", sorted(STAFF_ROLES))
async def test_staff_row_without_id_card_is_accepted(db_session: AsyncSession, role: Role) -> None:
    db_session.add(
        User(
            email="sonia.mehta@ahduni.edu.in",
            role=role,
            verification_status=VerificationStatus.APPROVED,
        )
    )
    await db_session.commit()
    db_session.expunge_all()

    user = (await db_session.execute(select(User))).scalar_one()
    assert not user.has_id_card
    assert user.id_card_uploaded_at is None
    assert user.id_card_consent_at is None
    assert user.onboarding_complete


async def test_deleting_photos_on_request(db_session: AsyncSession) -> None:
    """The UPDATE that DELETE /admin/users/{id}/id-card runs (api-design.md) passes the CHECKs."""
    await db_session.execute(
        text(
            "INSERT INTO users (email, id_card_front_path, id_card_back_path, "
            "id_card_uploaded_at, id_card_consent_at) "
            "VALUES ('aarav@ahduni.edu.in', :front, :back, now(), now())"
        ),
        {"front": FRONT, "back": BACK},
    )
    await db_session.commit()  # keep the row when the failing UPDATEs are rolled back

    async with expect_violation(db_session, "ck_users_id_card_paths_together"):
        await db_session.execute(text("UPDATE users SET id_card_front_path = NULL"))
    async with expect_violation(db_session, "ck_users_id_card_requires_consent"):
        await db_session.execute(text("UPDATE users SET id_card_consent_at = NULL"))

    await db_session.execute(
        text(
            "UPDATE users SET id_card_front_path = NULL, id_card_back_path = NULL, "
            "id_card_uploaded_at = NULL, id_card_consent_at = NULL"
        )
    )
    row = (
        await db_session.execute(
            text(
                "SELECT id_card_front_path, id_card_back_path, id_card_uploaded_at, "
                "id_card_consent_at FROM users"
            )
        )
    ).one()
    assert tuple(row) == (None, None, None, None)


# --- Types and migration -------------------------------------------------------------------


async def test_column_types(db_session: AsyncSession) -> None:
    rows = (
        await db_session.execute(
            text(
                "SELECT column_name, data_type, is_nullable, column_default "
                "FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'users'"
            )
        )
    ).all()
    columns = {
        row.column_name: (row.data_type, row.is_nullable, row.column_default)
        for row in rows
        if row.column_name in ID_CARD_COLUMNS
    }

    assert columns == {
        "id_card_front_path": ("text", "YES", None),
        "id_card_back_path": ("text", "YES", None),
        "id_card_uploaded_at": ("timestamp with time zone", "YES", None),
        "id_card_consent_at": ("timestamp with time zone", "YES", None),
    }


async def _users_schema(engine: AsyncEngine) -> dict[str, set[str]]:
    async def query(conn: AsyncConnection, sql: str) -> set[str]:
        return set((await conn.execute(text(sql))).scalars())

    async with engine.connect() as conn:
        return {
            "columns": await query(
                conn,
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'users'",
            ),
            "constraints": await query(
                conn, "SELECT conname FROM pg_constraint WHERE conrelid = 'users'::regclass"
            ),
            "indexes": await query(
                conn,
                "SELECT indexname FROM pg_indexes "
                "WHERE schemaname = 'public' AND tablename = 'users'",
            ),
        }


async def test_downgrading_0004_drops_only_the_id_card_columns(
    migrated_engine: AsyncEngine,
) -> None:
    cfg = make_alembic_config(migrated_engine.url.render_as_string(hide_password=False))
    try:
        await asyncio.to_thread(command.downgrade, cfg, "0004")
        at_0004 = await _users_schema(migrated_engine)
        await asyncio.to_thread(command.downgrade, cfg, "0003")
        at_0003 = await _users_schema(migrated_engine)
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")

    assert at_0004["columns"] - at_0003["columns"] == ID_CARD_COLUMNS
    assert at_0003["columns"] <= at_0004["columns"]
    assert at_0004["constraints"] - at_0003["constraints"] == ID_CARD_CHECKS
    assert at_0003["constraints"] <= at_0004["constraints"]
    assert at_0003["indexes"] == at_0004["indexes"]
