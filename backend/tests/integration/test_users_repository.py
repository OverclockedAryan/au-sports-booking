"""``app.repositories.users`` query by query, against PostgreSQL (#24, #35, #38)."""

import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now_utc, today_ist
from app.db.errors import constraint_name
from app.models.enums import RejectionCode, Role, VerificationStatus
from app.repositories import users as users_repo
from app.repositories.users import StudentListStatus, escape_like
from app.storage.id_cards import new_relative_path
from tests.factories import make_program, make_staff, make_student

pytestmark = pytest.mark.db

S = VerificationStatus


def _email(prefix: str = "u") -> str:
    return f"{prefix}.{uuid.uuid4().hex[:10]}@ahduni.edu.in"


# --- escape_like (no database) ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("term", "escaped"),
    [
        ("plain", "plain"),
        ("100%", "100\\%"),
        ("a_b", "a\\_b"),
        ("back\\slash", "back\\\\slash"),
        ("\\%", "\\\\\\%"),
        ("%_\\", "\\%\\_\\\\"),
        ("", ""),
    ],
)
def test_escape_like(term: str, escaped: str) -> None:
    assert escape_like(term) == escaped


# --- sign-in and staff bootstrap ----------------------------------------------------------------


async def test_insert_user_if_absent_normalizes_and_is_idempotent(
    db_session: AsyncSession,
) -> None:
    email = _email("Mixed")

    async def insert(address: str) -> uuid.UUID | None:
        return await users_repo.insert_user_if_absent(
            db_session,
            email=address,
            full_name="Mixed Case",
            role=Role.STUDENT,
            verification_status=S.PENDING,
            last_sign_in_at=now_utc(),
        )

    first = await insert(f"  {email.upper()} ")
    again = await insert(email)

    assert first is not None
    assert again is None
    user = await users_repo.get_user_by_email(db_session, f" {email.upper()}")
    assert user is not None
    assert user.id == first
    assert user.email == email.lower()


async def test_get_user_by_email_with_a_lock_and_for_unknown_emails(
    db_session: AsyncSession,
) -> None:
    student = await make_student(db_session, email=_email())

    locked = await users_repo.get_user_by_email(db_session, student.email, for_no_key_update=True)

    assert locked is student
    assert await users_repo.get_user_by_email(db_session, _email("nobody")) is None
    # A LIKE pattern is never a wildcard here: equality only.
    assert await users_repo.get_user_by_email(db_session, "%@ahduni.edu.in") is None


async def test_super_admin_exists_and_add_staff_user(db_session: AsyncSession) -> None:
    exists_before = await users_repo.super_admin_exists(db_session)
    staff = await users_repo.add_staff_user(
        db_session, email=_email("staff"), role=Role.SUPER_ADMIN
    )

    assert await users_repo.super_admin_exists(db_session) is True
    assert staff.verification_status == S.APPROVED
    assert staff.verified_until is None
    assert staff.full_name is None
    assert isinstance(exists_before, bool)


async def test_add_staff_user_with_an_existing_email_raises(db_session: AsyncSession) -> None:
    student = await make_student(db_session, email=_email())

    with pytest.raises(IntegrityError) as excinfo:
        await users_repo.add_staff_user(db_session, email=student.email, role=Role.VIEW_ONLY)

    assert constraint_name(excinfo.value) == "uq_users_email"
    await db_session.rollback()


# --- ID checks queries --------------------------------------------------------------------------


async def test_get_student_and_its_locking_twin_ignore_staff_and_unknown_ids(
    db_session: AsyncSession,
) -> None:
    student = await make_student(db_session)
    staff = await make_staff(db_session)

    for get in (users_repo.get_student, users_repo.get_student_for_no_key_update):
        assert (await get(db_session, student.id)) is student
        assert await get(db_session, staff.id) is None
        assert await get(db_session, uuid.uuid4()) is None


async def test_get_for_update_returns_staff_too_and_none_for_unknown(
    db_session: AsyncSession,
) -> None:
    staff = await make_staff(db_session)

    assert await users_repo.get_for_update(db_session, staff.id) is staff
    assert await users_repo.get_for_update(db_session, uuid.uuid4()) is None


async def test_status_filters_never_return_staff(db_session: AsyncSession) -> None:
    tag = uuid.uuid4().hex[:10]
    await make_staff(db_session, full_name=f"Staff {tag}")
    await make_staff(db_session, role=Role.VIEW_ONLY, full_name=f"Viewer {tag}")

    for status in StudentListStatus:
        page = await users_repo.list_students(db_session, status=status, today=today_ist(), q=tag)
        assert page.students == []
        assert page.total == 0


async def test_list_students_pages_with_offset_and_total(db_session: AsyncSession) -> None:
    tag = uuid.uuid4().hex[:10]
    for index in range(3):
        await make_student(
            db_session,
            status=S.REVOKED,
            full_name=f"R{index} {tag}",
            rejected_at=now_utc() - timedelta(hours=index),
        )

    page = await users_repo.list_students(
        db_session,
        status=StudentListStatus.REVOKED,
        today=today_ist(),
        q=tag,
        page=2,
        page_size=2,
    )

    assert page.total == 3
    assert [s.full_name for s in page.students] == [f"R2 {tag}"]  # newest rejection first


async def test_pending_queue_counts_only_complete_pending_students(
    db_session: AsyncSession,
) -> None:
    before = await users_repo.pending_queue(db_session)
    oldest = now_utc() - timedelta(days=3650)
    await make_student(db_session, status=S.PENDING, id_card_uploaded_at=oldest)
    await make_student(db_session, status=S.PENDING, with_id_card=False)  # still onboarding
    await make_student(db_session, status=S.REVOKED)
    await make_staff(db_session)

    after = await users_repo.pending_queue(db_session)

    assert after.waiting_count == before.waiting_count + 1
    assert after.oldest_waiting_since == oldest


async def test_replace_id_card_queues_the_check_and_clears_only_the_rejection(
    db_session: AsyncSession,
) -> None:
    rejecter = await make_staff(db_session)
    program = await make_program(db_session)
    lapsed = date(2026, 1, 31)
    student = await make_student(
        db_session,
        status=S.REVOKED,
        verified_until=lapsed,
        rejection_code=RejectionCode.NOT_AU_ID,
        rejection_message="Not an AU card",
        rejected_at=now_utc(),
        rejected_by=rejecter.id,
    )
    front, back, now = new_relative_path(), new_relative_path(), now_utc()

    await users_repo.replace_id_card(
        db_session,
        student,
        program_id=program.id,
        admission_year=2024,
        front_path=front,
        back_path=back,
        now=now,
    )
    await db_session.refresh(student)

    assert student.verification_status == S.PENDING
    assert (student.id_card_front_path, student.id_card_back_path) == (front, back)
    assert student.id_card_uploaded_at == student.id_card_consent_at == now
    assert (student.program_id, student.admission_year) == (program.id, 2024)
    assert student.rejection_code is None
    assert student.rejection_message is None
    assert student.rejected_at is None
    assert student.rejected_by is None
    assert student.verified_until == lapsed


async def test_replace_id_card_refuses_a_path_outside_the_stored_format(
    db_session: AsyncSession,
) -> None:
    program = await make_program(db_session)
    student = await make_student(db_session, status=S.PENDING, with_id_card=False)

    with pytest.raises(IntegrityError) as excinfo:
        await users_repo.replace_id_card(
            db_session,
            student,
            program_id=program.id,
            admission_year=2024,
            front_path="../../etc/passwd",
            back_path=new_relative_path(),
            now=now_utc(),
        )

    assert constraint_name(excinfo.value) == "ck_users_id_card_path_format"
    await db_session.rollback()
