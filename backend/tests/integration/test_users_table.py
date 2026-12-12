"""users table: role and verification CHECKs, lowercase unique email, indexes, enum parity (#13)."""

import asyncio
import re
from datetime import date
from enum import StrEnum

import pytest
from alembic import command
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import selectinload

from app.core.time import now_utc
from app.models import Program, User
from app.models.enums import STAFF_ROLES, RejectionCode, Role, VerificationStatus
from tests.conftest import make_alembic_config
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db

EXPIRY = date(2027, 6, 30)
STAFF = sorted(STAFF_ROLES)
NOT_APPROVED = [
    VerificationStatus.PENDING,
    VerificationStatus.REVOKED,
    VerificationStatus.EXPIRED,
]


# --- Approved students need an expiry; staff are always APPROVED and never expire ----------


async def test_approved_student_without_expiry_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_users_approved_student_has_expiry"):
        db_session.add(
            User(email="aarav@ahduni.edu.in", verification_status=VerificationStatus.APPROVED)
        )


async def test_approved_student_with_expiry_is_accepted(db_session: AsyncSession) -> None:
    db_session.add(
        User(
            email="aarav@ahduni.edu.in",
            verification_status=VerificationStatus.APPROVED,
            verified_until=EXPIRY,
        )
    )
    await db_session.flush()


@pytest.mark.parametrize("status", NOT_APPROVED)
async def test_student_not_approved_needs_no_expiry(
    db_session: AsyncSession, status: VerificationStatus
) -> None:
    db_session.add(User(email="aarav@ahduni.edu.in", verification_status=status))
    await db_session.flush()


@pytest.mark.parametrize("role", STAFF)
async def test_approved_staff_without_expiry_is_accepted(
    db_session: AsyncSession, role: Role
) -> None:
    db_session.add(
        User(
            email="staff@ahduni.edu.in", role=role, verification_status=VerificationStatus.APPROVED
        )
    )
    await db_session.flush()


@pytest.mark.parametrize("status", NOT_APPROVED)
@pytest.mark.parametrize("role", STAFF)
async def test_staff_that_is_not_approved_is_rejected(
    db_session: AsyncSession, role: Role, status: VerificationStatus
) -> None:
    async with expect_violation(db_session, "ck_users_staff_always_approved"):
        db_session.add(User(email="staff@ahduni.edu.in", role=role, verification_status=status))


@pytest.mark.parametrize("role", STAFF)
async def test_staff_with_an_expiry_is_rejected(db_session: AsyncSession, role: Role) -> None:
    async with expect_violation(db_session, "ck_users_staff_always_approved"):
        db_session.add(
            User(
                email="staff@ahduni.edu.in",
                role=role,
                verification_status=VerificationStatus.APPROVED,
                verified_until=EXPIRY,
            )
        )


async def test_promoting_and_removing_staff_in_one_update(db_session: AsyncSession) -> None:
    """The UPDATEs database.md prescribes for Staff & roles satisfy both CHECKs."""
    await db_session.execute(
        text(
            "INSERT INTO users (email, verification_status, verified_until) "
            "VALUES ('aarav@ahduni.edu.in', 'APPROVED', :expiry)"
        ),
        {"expiry": EXPIRY},
    )
    await db_session.commit()  # keep the row when the failing UPDATE is rolled back

    async with expect_violation(db_session, "ck_users_staff_always_approved"):
        await db_session.execute(text("UPDATE users SET role = 'view_only'"))

    await db_session.execute(
        text(
            "UPDATE users SET role = 'view_only', verification_status = 'APPROVED', "
            "verified_until = NULL, expiry_reminder_sent_at = NULL"
        )
    )
    await db_session.execute(
        text(
            "UPDATE users SET role = 'student', verification_status = 'PENDING', "
            "verified_until = NULL, expiry_reminder_sent_at = NULL"
        )
    )
    row = (await db_session.execute(text("SELECT role, verification_status FROM users"))).one()
    assert tuple(row) == ("student", "PENDING")


# --- Allowed values -----------------------------------------------------------------------


async def test_unknown_role_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_users_role"):
        await db_session.execute(
            text(
                "INSERT INTO users (email, role, verification_status) "
                "VALUES ('x@ahduni.edu.in', 'admin', 'APPROVED')"
            )
        )


async def test_unknown_verification_status_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_users_verification_status"):
        await db_session.execute(
            text(
                "INSERT INTO users (email, verification_status) "
                "VALUES ('x@ahduni.edu.in', 'REJECTED')"
            )
        )


async def test_unknown_rejection_code_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_users_rejection_code"):
        await db_session.execute(
            text(
                "INSERT INTO users (email, verification_status, rejection_code) "
                "VALUES ('x@ahduni.edu.in', 'REVOKED', 'BLURRY')"
            )
        )


@pytest.mark.parametrize(
    ("constraint", "enum_cls"),
    [
        ("ck_users_role", Role),
        ("ck_users_verification_status", VerificationStatus),
        ("ck_users_rejection_code", RejectionCode),
    ],
)
async def test_check_constraint_values_match_the_enum(
    db_session: AsyncSession, constraint: str, enum_cls: type[StrEnum]
) -> None:
    definition = (
        await db_session.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = :name AND conrelid = 'users'::regclass"
            ),
            {"name": constraint},
        )
    ).scalar_one()

    assert set(re.findall(r"'([^']*)'", definition)) == {member.value for member in enum_cls}


# --- Email --------------------------------------------------------------------------------


async def test_raw_mixed_case_email_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_users_email_lowercase"):
        await db_session.execute(
            text("INSERT INTO users (email) VALUES ('Aarav.P1@ahduni.edu.in')")
        )


async def test_model_stores_email_lowercase(db_session: AsyncSession) -> None:
    db_session.add(User(email="Aarav.P1@ahduni.edu.in"))
    await db_session.flush()

    stored = (await db_session.execute(text("SELECT email FROM users"))).scalar_one()
    assert stored == "aarav.p1@ahduni.edu.in"


async def test_duplicate_email_is_rejected(db_session: AsyncSession) -> None:
    db_session.add(User(email="aarav.p1@ahduni.edu.in"))
    await db_session.commit()

    async with expect_violation(db_session, "uq_users_email"):
        db_session.add(User(email="AARAV.P1@ahduni.edu.in"))


# --- Rows as sign-in and Staff & roles create them ----------------------------------------


async def test_new_row_defaults(db_session: AsyncSession) -> None:
    await db_session.execute(text("INSERT INTO users (email) VALUES ('aarav@ahduni.edu.in')"))

    user = (await db_session.execute(select(User))).scalar_one()
    assert user.role is Role.STUDENT
    assert user.verification_status is VerificationStatus.PENDING
    assert user.id is not None
    assert user.created_at.tzinfo is not None
    assert user.verified_until is None


async def test_pre_created_staff_row_is_accepted(db_session: AsyncSession) -> None:
    await db_session.execute(
        text(
            "INSERT INTO users (email, role, verification_status) "
            "VALUES ('kunal.shah@ahduni.edu.in', 'view_only', 'APPROVED')"
        )
    )

    user = (await db_session.execute(select(User))).scalar_one()
    assert user.role is Role.VIEW_ONLY
    assert user.is_staff
    assert user.full_name is None
    assert user.last_sign_in_at is None
    assert user.verified_until is None


async def test_relationships(db_session: AsyncSession) -> None:
    program = Program(name="BTech", duration_years=4)
    admin = User(
        email="sonia.mehta@ahduni.edu.in",
        full_name="Sonia Mehta",
        role=Role.SUPER_ADMIN,
        verification_status=VerificationStatus.APPROVED,
    )
    db_session.add_all([program, admin])
    await db_session.flush()
    db_session.add_all(
        [
            User(
                email="aarav@ahduni.edu.in",
                program_id=program.id,
                admission_year=2024,
                verification_status=VerificationStatus.APPROVED,
                verified_until=EXPIRY,
                approved_by=admin.id,
                approved_at=now_utc(),
            ),
            User(
                email="riya@ahduni.edu.in",
                verification_status=VerificationStatus.REVOKED,
                rejection_code=RejectionCode.OTHER,
                rejection_message="The card is cut off at the bottom.",
                rejected_by=admin.id,
                rejected_at=now_utc(),
            ),
        ]
    )
    await db_session.commit()
    db_session.expunge_all()

    result = await db_session.execute(
        select(User).options(
            selectinload(User.program),
            selectinload(User.approver),
            selectinload(User.rejecter),
        )
    )
    users = {user.email: user for user in result.scalars()}

    approved = users["aarav@ahduni.edu.in"]
    assert approved.program is not None
    assert approved.program.name == "BTech"
    assert approved.approver is not None
    assert approved.approver.email == "sonia.mehta@ahduni.edu.in"

    rejected = users["riya@ahduni.edu.in"]
    assert rejected.rejection_code is RejectionCode.OTHER
    assert rejected.rejecter is not None
    assert rejected.rejecter.email == "sonia.mehta@ahduni.edu.in"

    assert users["sonia.mehta@ahduni.edu.in"].approver is None


# --- Indexes and migration ----------------------------------------------------------------


def _normalize_indexdef(indexdef: str) -> str:
    without_casts = re.sub(r"::(character varying|text)", "", indexdef)
    return " ".join(without_casts.replace("(", " ").replace(")", " ").split())


@pytest.mark.parametrize(
    ("index", "expected_tail"),
    [
        ("idx_users_staff", "USING btree role WHERE role <> 'student'"),
        (
            "idx_users_status_verified_until",
            "USING btree verification_status, verified_until",
        ),
    ],
)
async def test_indexes(db_session: AsyncSession, index: str, expected_tail: str) -> None:
    indexdef = (
        await db_session.execute(
            text("SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' AND indexname = :n"),
            {"n": index},
        )
    ).scalar_one()

    # e.g. "CREATE INDEX idx_users_staff ON public.users USING btree (role)
    #       WHERE ((role)::text <> 'student'::text)"
    normalized = _normalize_indexdef(indexdef)
    assert re.search(r" ON (public\.)?users USING ", normalized)
    assert normalized.endswith(expected_tail)


async def test_downgrading_0003_drops_users(migrated_engine: AsyncEngine) -> None:
    cfg = make_alembic_config(migrated_engine.url.render_as_string(hide_password=False))
    try:
        await asyncio.to_thread(command.downgrade, cfg, "0002")
        async with migrated_engine.connect() as conn:
            tables = await conn.run_sync(
                lambda sync_conn: set(inspect(sync_conn).get_table_names())
            )
        assert "users" not in tables
        assert {"programs", "sports", "venues"} <= tables
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")
