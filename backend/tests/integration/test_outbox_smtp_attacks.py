"""Attacks on the outbox worker with the real SMTP sender and an in-process SMTP server (#145)."""

import io
import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.logging import JsonFormatter, RedactionFilter
from app.models import EmailOutbox
from app.models.enums import EmailStatus, EmailTemplate
from app.repositories.email_outbox import enqueue_email
from app.services.email import render as render_module
from app.services.email.render import RenderedEmail
from app.services.email.smtp import SmtpEmailSender, SmtpSettings
from app.worker.outbox import SMTP_AUTH_PAUSE_SECONDS, OutboxWorker
from tests.conftest import CommittedDb
from tests.fake_email import FakeClock, make_settings
from tests.fake_smtp import GOOD_PASSWORD, GOOD_USERNAME, FakeSmtpServer, smtp_server  # noqa: F401

pytestmark = [
    pytest.mark.db,
    pytest.mark.slow,
    pytest.mark.filterwarnings("ignore:Requiring AUTH:UserWarning"),
]

T0 = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def _worker(
    db: CommittedDb,
    server: FakeSmtpServer,
    clock: FakeClock,
    *,
    username: str | None = GOOD_USERNAME,
    password: str | None = GOOD_PASSWORD,
    **settings: object,
) -> OutboxWorker:
    sender = SmtpEmailSender(
        SmtpSettings(
            host="127.0.0.1",
            port=server.port,
            security="none",
            from_address="AU Sports Booking <sender@example.test>",
            username=username,
            password=password,
            timeout=5,
        )
    )
    return OutboxWorker(
        async_sessionmaker(db.engine, expire_on_commit=False),
        sender,
        make_settings(redact=(GOOD_PASSWORD,), **settings),
        clock=clock,
    )


async def _queue(db: CommittedDb, to_email: str = "student@ahduni.edu.in") -> None:
    async with db.session() as session:
        email = await enqueue_email(
            session,
            to_email=to_email,
            template=EmailTemplate.VERIFICATION_APPROVED,
            payload={"first_name": "Asha"},
        )
        email.next_attempt_at = T0
        await session.commit()


async def _row(db: CommittedDb) -> EmailOutbox:
    async with db.session() as session:
        return (await session.execute(select(EmailOutbox))).scalar_one()


def _render_with(monkeypatch: pytest.MonkeyPatch, rendered: RenderedEmail) -> None:
    def renderer(_payload: Mapping[str, object]) -> RenderedEmail:
        return rendered

    monkeypatch.setattr(
        render_module, "_RENDERERS", {EmailTemplate.VERIFICATION_APPROVED: renderer}
    )


# --- header injection ------------------------------------------------------------------------


async def test_a_rendered_subject_with_a_line_break_fails_the_row_at_once(
    committed_db: CommittedDb,
    smtp_server: FakeSmtpServer,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The subject carries staff-typed text one day (a court name, a reason); a line break in it
    # must neither inject a header nor burn EMAIL_MAX_ATTEMPTS retries over an hour.
    _render_with(monkeypatch, RenderedEmail("Cancelled\r\nBcc: attacker@evil.test", "body"))
    await _queue(committed_db)

    await _worker(committed_db, smtp_server, FakeClock(T0)).tick()

    row = await _row(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.FAILED, 1)
    assert row.last_error is not None
    assert row.last_error.startswith("PermanentEmailError")
    assert "attacker" not in row.last_error
    assert smtp_server.messages == []


# --- recipient injection ---------------------------------------------------------------------


async def test_a_row_addressed_to_a_list_fails_and_reaches_nobody(
    committed_db: CommittedDb,
    smtp_server: FakeSmtpServer,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # enqueue_email only lowercases the address, so a row can hold anything up to 320 chars.
    _render_with(monkeypatch, RenderedEmail("Approved", "body"))
    await _queue(committed_db, to_email="victim@ahduni.edu.in, attacker@evil.test")

    await _worker(committed_db, smtp_server, FakeClock(T0)).tick()

    row = await _row(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.FAILED, 1)
    assert smtp_server.envelopes == []


# --- configuration problems keep the email ---------------------------------------------------


async def test_missing_credentials_pause_the_worker_and_keep_the_email(
    committed_db: CommittedDb,
    smtp_server: FakeSmtpServer,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # SMTP_USERNAME / SMTP_PASSWORD left empty against a server that needs a login (Gmail
    # answers MAIL FROM with "530 5.7.0 Authentication Required"): retried later, not lost.
    _render_with(monkeypatch, RenderedEmail("Approved", "body"))
    await _queue(committed_db)
    clock = FakeClock(T0)

    result = await _worker(committed_db, smtp_server, clock, username=None, password=None).tick()

    assert result.sleep_seconds == SMTP_AUTH_PAUSE_SECONDS
    row = await _row(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.PENDING, 0)
    assert row.next_attempt_at == T0 + timedelta(seconds=SMTP_AUTH_PAUSE_SECONDS)

    clock.advance(seconds=SMTP_AUTH_PAUSE_SECONDS)  # the credentials were set meanwhile
    await _worker(committed_db, smtp_server, clock).tick()
    assert (await _row(committed_db)).status is EmailStatus.SENT


async def test_a_quota_reply_after_the_data_keeps_the_email_uncounted(
    committed_db: CommittedDb,
    smtp_server: FakeSmtpServer,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _render_with(monkeypatch, RenderedEmail("Approved", "body"))
    smtp_server.data_reply = "550 5.4.5 Daily user sending limit exceeded."
    await _queue(committed_db)

    result = await _worker(
        committed_db, smtp_server, FakeClock(T0), quota_pause_seconds=1800
    ).tick()

    assert result.sleep_seconds == 1800
    row = await _row(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.PENDING, 0)
    assert (
        row.last_error
        == "QuotaExceededError smtp_code=550: 5.4.5 Daily user sending limit exceeded."
    )


async def test_a_rejection_that_only_quotes_5_4_5_fails_the_row_without_a_pause(
    committed_db: CommittedDb,
    smtp_server: FakeSmtpServer,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _render_with(monkeypatch, RenderedEmail("Approved", "body"))
    smtp_server.rcpt_reply = "550 5.1.1 <ravi.5.4.5@ahduni.edu.in>: Recipient address rejected"
    await _queue(committed_db, to_email="ravi.5.4.5@ahduni.edu.in")

    result = await _worker(committed_db, smtp_server, FakeClock(T0)).tick()

    assert result.sleep_seconds == 5  # nothing else due; no hour-long quota pause
    row = await _row(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.FAILED, 1)


async def test_an_unknown_template_fails_and_never_reaches_the_server(
    committed_db: CommittedDb,
    smtp_server: FakeSmtpServer,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(render_module, "_RENDERERS", {})
    await _queue(committed_db)

    await _worker(committed_db, smtp_server, FakeClock(T0)).tick()

    row = await _row(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.FAILED, 1)
    assert row.last_error is not None
    assert row.last_error.startswith("UnknownTemplateError")
    assert smtp_server.logins == []
    assert smtp_server.envelopes == []


# --- logs ------------------------------------------------------------------------------------


async def test_worker_logs_with_the_real_sender_carry_no_password_or_recipient(
    committed_db: CommittedDb,
    smtp_server: FakeSmtpServer,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _render_with(monkeypatch, RenderedEmail("Approved", "body"))
    wrong = "wrong-app-password-4321"
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactionFilter())
    # Everything the process logs, except the fake server's own "mail.log" (not app code).
    handler.addFilter(lambda record: not record.name.startswith("mail."))
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        await _queue(committed_db, to_email="private.student@ahduni.edu.in")
        clock = FakeClock(T0)
        await _worker(committed_db, smtp_server, clock, password=wrong).tick()  # 535: paused
        clock.advance(seconds=SMTP_AUTH_PAUSE_SECONDS)
        smtp_server.rcpt_reply = "550 5.1.1 <private.student@ahduni.edu.in>: unknown user"
        await _worker(committed_db, smtp_server, clock).tick()  # permanent: failed
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)

    output = stream.getvalue()
    assert '"msg": "email.paused"' in output
    assert '"msg": "email.failed"' in output
    for secret in (wrong, GOOD_PASSWORD, "private.student"):
        assert secret not in output
