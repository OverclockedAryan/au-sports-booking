"""email_outbox table: CHECKs, defaults, the pending index and enqueue_email() (#18)."""

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import cast

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import EmailOutbox
from app.models.enums import EmailStatus, EmailTemplate
from app.repositories.email_outbox import enqueue_email
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db


async def _insert(session: AsyncSession, **columns: object) -> None:
    """Raw INSERT with valid defaults for the required columns, overridden by ``columns``."""
    values: dict[str, object] = {
        "to_email": "aarav@ahduni.edu.in",
        "template": "VERIFICATION_APPROVED",
        **columns,
    }
    names = ", ".join(values)
    params = ", ".join(f":{name}" for name in values)
    sql = f"INSERT INTO email_outbox ({names}) VALUES ({params})"  # noqa: S608 (test-owned names)
    await session.execute(text(sql), values)


# --- CHECKs -------------------------------------------------------------------------------


async def test_unknown_template_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_email_outbox_template"):
        await _insert(db_session, template="BOOKING_CONFIRMED")


async def test_unknown_status_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_email_outbox_status"):
        await _insert(db_session, status="QUEUED")


async def test_negative_attempts_are_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_email_outbox_attempts_non_negative"):
        await _insert(db_session, attempts=-1)


async def test_mixed_case_address_is_rejected(db_session: AsyncSession) -> None:
    async with expect_violation(db_session, "ck_email_outbox_to_email_lowercase"):
        await _insert(db_session, to_email="Aarav.P1@ahduni.edu.in")


@pytest.mark.parametrize("template", list(EmailTemplate))
@pytest.mark.parametrize("status", list(EmailStatus))
async def test_every_template_and_status_is_accepted(
    db_session: AsyncSession, template: EmailTemplate, status: EmailStatus
) -> None:
    await _insert(db_session, template=template.value, status=status.value, attempts=0)


@pytest.mark.parametrize(
    ("constraint", "enum_cls"),
    [("ck_email_outbox_template", EmailTemplate), ("ck_email_outbox_status", EmailStatus)],
)
async def test_check_constraint_values_match_the_enum(
    db_session: AsyncSession, constraint: str, enum_cls: type[StrEnum]
) -> None:
    definition = (
        await db_session.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = :name AND conrelid = 'email_outbox'::regclass"
            ),
            {"name": constraint},
        )
    ).scalar_one()

    assert set(re.findall(r"'([^']*)'", definition)) == {member.value for member in enum_cls}


# --- Defaults and the repository ----------------------------------------------------------


async def test_new_row_defaults(db_session: AsyncSession) -> None:
    await _insert(db_session)

    email = (await db_session.execute(select(EmailOutbox))).scalar_one()
    assert email.id is not None
    assert email.template is EmailTemplate.VERIFICATION_APPROVED
    assert email.payload == {}
    assert email.status is EmailStatus.PENDING
    assert email.attempts == 0
    assert email.next_attempt_at.tzinfo is not None
    assert email.created_at.tzinfo is not None
    assert email.last_error is None
    assert email.sent_at is None


async def test_enqueue_email_queues_a_pending_row(db_session: AsyncSession) -> None:
    email = await enqueue_email(
        db_session,
        to_email=" Aarav.P1@ahduni.edu.in",
        template=EmailTemplate.BOOKING_CANCELLED_BY_ADMIN,
        payload={
            "first_name": "Aarav",
            "court": "Badminton Court 1",
            "start": datetime(2026, 12, 12, 9, 0, tzinfo=UTC),
            "reason": "Practice",
        },
    )

    row = (
        await db_session.execute(
            text(
                "SELECT to_email, template, status, attempts, payload, next_attempt_at, sent_at "
                "FROM email_outbox WHERE id = :id"
            ),
            {"id": email.id},
        )
    ).one()
    assert row.to_email == "aarav.p1@ahduni.edu.in"
    assert row.template == "BOOKING_CANCELLED_BY_ADMIN"
    assert row.status == "PENDING"
    assert row.attempts == 0
    assert row.payload == {
        "first_name": "Aarav",
        "court": "Badminton Court 1",
        "start": "2026-12-12T14:30:00+05:30",
        "reason": "Practice",
    }
    assert row.next_attempt_at is not None
    assert row.sent_at is None


# --- Index --------------------------------------------------------------------------------


def _normalize_indexdef(indexdef: str) -> str:
    without_casts = re.sub(r"::(character varying|text)", "", indexdef)
    return " ".join(without_casts.replace("(", " ").replace(")", " ").split())


async def test_pending_index(db_session: AsyncSession) -> None:
    indexdef = (
        await db_session.execute(
            text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE schemaname = 'public' AND indexname = 'idx_email_outbox_pending'"
            )
        )
    ).scalar_one()

    # "CREATE INDEX idx_email_outbox_pending ON public.email_outbox USING btree (next_attempt_at)
    #  WHERE ((status)::text = 'PENDING'::text)"
    normalized = _normalize_indexdef(indexdef)
    assert re.search(r" ON (public\.)?email_outbox USING ", normalized)
    assert normalized.endswith("USING btree next_attempt_at WHERE status = 'PENDING'")


# --- Attacks --------------------------------------------------------------------------------


async def test_a_nul_character_in_the_payload_is_refused_before_the_flush(
    db_session: AsyncSession,
) -> None:
    with pytest.raises(ValueError, match="NUL"):
        await enqueue_email(
            db_session,
            to_email="aarav@ahduni.edu.in",
            template=EmailTemplate.BOOKING_CANCELLED_BY_ADMIN,
            payload={"reason": "closed\x00"},
        )

    assert (await db_session.scalar(select(EmailOutbox.id).limit(1))) is None
    assert len(db_session.new) == 0


@pytest.mark.parametrize(
    "address",
    [
        "  MIXED.Case@AhDuni.Edu.In\t",
        "aarav+tag@ahduni.edu.in",
        "o'brien@ahduni.edu.in",
    ],
)
async def test_enqueue_email_stores_odd_addresses_lowercase(
    db_session: AsyncSession, address: str
) -> None:
    email = await enqueue_email(
        db_session,
        to_email=address,
        template=EmailTemplate.VERIFICATION_APPROVED,
        payload={},
    )

    stored = await db_session.scalar(
        text("SELECT to_email FROM email_outbox WHERE id = :id"), {"id": email.id}
    )
    assert stored == address.strip().lower()


async def test_an_address_longer_than_320_characters_is_rejected(
    db_session: AsyncSession,
) -> None:
    with pytest.raises(DBAPIError) as excinfo:
        await enqueue_email(
            db_session,
            to_email="a" * 310 + "@ahduni.edu.in",
            template=EmailTemplate.VERIFICATION_APPROVED,
            payload={},
        )
    await db_session.rollback()
    assert getattr(excinfo.value.orig, "sqlstate", None) == "22001"


@pytest.mark.parametrize("template", ["verification_approved", "WELCOME", ""])
async def test_enqueue_email_refuses_a_template_outside_the_four(template: str) -> None:
    with pytest.raises(ValueError):
        await enqueue_email(
            cast(AsyncSession, None),
            to_email="aarav@ahduni.edu.in",
            template=cast(EmailTemplate, template),
            payload={},
        )
