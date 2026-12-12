"""The outbox worker with the real SMTP sender against an in-process SMTP server (#145)."""

import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.models import EmailOutbox
from app.models.enums import EmailStatus, EmailTemplate
from app.repositories.email_outbox import enqueue_email
from app.services.email.smtp import SmtpEmailSender, SmtpSettings
from app.worker.outbox import SMTP_AUTH_PAUSE_SECONDS, OutboxWorker
from tests.conftest import CommittedDb
from tests.fake_email import FakeClock, make_settings, stub_renderers  # noqa: F401
from tests.fake_smtp import GOOD_PASSWORD, GOOD_USERNAME, FakeSmtpServer, smtp_server  # noqa: F401

pytestmark = [
    pytest.mark.db,
    pytest.mark.slow,
    pytest.mark.usefixtures("stub_renderers"),
    pytest.mark.filterwarnings("ignore:Requiring AUTH:UserWarning"),
]

T0 = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def _worker(
    db: CommittedDb, server: FakeSmtpServer, clock: FakeClock, *, password: str = GOOD_PASSWORD
) -> OutboxWorker:
    sender = SmtpEmailSender(
        SmtpSettings(
            host="127.0.0.1",
            port=server.port,
            security="none",
            from_address="AU Sports Booking <sender@example.test>",
            username=GOOD_USERNAME,
            password=password,
            timeout=5,
        )
    )
    settings = make_settings(daily_limit=2, redact=(password,))
    return OutboxWorker(
        async_sessionmaker(db.engine, expire_on_commit=False), sender, settings, clock=clock
    )


async def _queue(db: CommittedDb, count: int) -> None:
    async with db.session() as session:
        for i in range(count):
            email = await enqueue_email(
                session,
                to_email=f"student{i}@ahduni.edu.in",
                template=EmailTemplate.VERIFICATION_APPROVED,
                payload={},
            )
            email.next_attempt_at = T0
            email.created_at = T0 + timedelta(seconds=i)
        await session.commit()


async def _rows(db: CommittedDb) -> list[EmailOutbox]:
    async with db.session() as session:
        result = await session.execute(select(EmailOutbox).order_by(EmailOutbox.created_at))
        return list(result.scalars())


async def test_emails_above_the_daily_limit_wait_for_the_next_day(
    committed_db: CommittedDb,
    smtp_server: FakeSmtpServer,  # noqa: F811
) -> None:
    clock = FakeClock(T0)
    worker = _worker(committed_db, smtp_server, clock)
    await _queue(committed_db, 3)

    await worker.tick()
    await worker.tick()  # budget used up: nothing more is sent today

    assert [m["To"] for m in smtp_server.messages] == [
        "student0@ahduni.edu.in",
        "student1@ahduni.edu.in",
    ]
    rows = await _rows(committed_db)
    assert [row.status for row in rows] == [EmailStatus.SENT, EmailStatus.SENT, EmailStatus.PENDING]
    assert rows[2].attempts == 0  # waiting is not failing

    clock.advance(hours=25)
    await worker.tick()

    assert len(smtp_server.messages) == 3
    assert (await _rows(committed_db))[2].status is EmailStatus.SENT


async def test_wrong_credentials_pause_the_worker_and_the_email_is_kept_and_retried(
    committed_db: CommittedDb,
    smtp_server: FakeSmtpServer,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    wrong = "wrong-app-password-9999"
    clock = FakeClock(T0)
    await _queue(committed_db, 1)
    caplog.set_level(logging.DEBUG)

    result = await _worker(committed_db, smtp_server, clock, password=wrong).tick()

    assert result.sleep_seconds == SMTP_AUTH_PAUSE_SECONDS
    (row,) = await _rows(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.PENDING, 0)
    assert row.last_error is not None
    assert "SMTP login was rejected" in row.last_error
    assert wrong not in row.last_error and GOOD_PASSWORD not in row.last_error
    assert wrong not in caplog.text and GOOD_PASSWORD not in caplog.text
    assert smtp_server.messages == []

    # The credentials are fixed and the pause is over: the same email goes out.
    clock.advance(seconds=SMTP_AUTH_PAUSE_SECONDS + 1)
    await _worker(committed_db, smtp_server, clock).tick()

    (row,) = await _rows(committed_db)
    assert row.status is EmailStatus.SENT
    assert len(smtp_server.messages) == 1
