"""The email outbox worker against real PostgreSQL (#74): claiming, retries, throttling, order.

Every test commits for real (``committed_db``) because the worker owns its transactions. The
sender is a fake and the clock is injected; no test talks to an SMTP server.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.models import EmailOutbox
from app.models.enums import EmailStatus, EmailTemplate
from app.repositories.email_outbox import claim_next_due, enqueue_email
from app.services.email import render as render_module
from app.services.email.render import EmailRenderError
from app.services.email.sender import (
    PermanentEmailError,
    QuotaExceededError,
    SmtpAuthError,
    TemporaryEmailError,
)
from app.worker.outbox import SMTP_AUTH_PAUSE_SECONDS, OutboxWorker
from tests.conftest import CommittedDb, run_concurrently
from tests.fake_email import FakeClock, FakeEmailSender, make_settings, stub_renderers  # noqa: F401

pytestmark = [pytest.mark.db, pytest.mark.slow, pytest.mark.usefixtures("stub_renderers")]

T0 = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def _factory(db: CommittedDb) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db.engine, expire_on_commit=False)


async def _queue(
    db: CommittedDb,
    *,
    count: int = 1,
    template: EmailTemplate = EmailTemplate.VERIFICATION_APPROVED,
    due: datetime = T0,
    prefix: str = "student",
) -> list[str]:
    """Insert ``count`` due rows and return their recipient addresses."""
    addresses = [f"{prefix}{i}@ahduni.edu.in" for i in range(count)]
    async with db.session() as session:
        for address in addresses:
            email = await enqueue_email(session, to_email=address, template=template, payload={})
            email.next_attempt_at = due
            email.created_at = due
        await session.commit()
    return addresses


async def _rows(db: CommittedDb) -> list[EmailOutbox]:
    async with db.session() as session:
        result = await session.execute(select(EmailOutbox).order_by(EmailOutbox.to_email))
        return list(result.scalars())


def _worker(
    db: CommittedDb,
    sender: FakeEmailSender,
    clock: FakeClock,
    **settings: object,
) -> OutboxWorker:
    return OutboxWorker(_factory(db), sender, make_settings(**settings), clock=clock)


# --- sending --------------------------------------------------------------------------------


async def test_a_pending_row_is_sent_once_and_the_next_tick_does_nothing(
    committed_db: CommittedDb,
) -> None:
    clock, sender = FakeClock(T0), FakeEmailSender()
    await _queue(committed_db)
    worker = _worker(committed_db, sender, clock)

    first = await worker.tick()
    second = await worker.tick()

    assert first.processed == 1
    assert second.processed == 0
    assert second.sleep_seconds == 5
    assert sender.recipients == ["student0@ahduni.edu.in"]
    (row,) = await _rows(committed_db)
    assert row.status is EmailStatus.SENT
    assert row.sent_at == T0
    assert row.attempts == 1
    assert row.last_error is None


async def test_a_row_that_is_not_due_yet_is_left_alone(committed_db: CommittedDb) -> None:
    await _queue(committed_db, due=T0 + timedelta(minutes=5))
    sender = FakeEmailSender()

    result = await _worker(committed_db, sender, FakeClock(T0)).tick()

    assert result.processed == 0
    assert sender.sent == []


async def test_the_sender_gets_the_rendered_message(committed_db: CommittedDb) -> None:
    await _queue(committed_db, template=EmailTemplate.VERIFICATION_REVOKED)
    sender = FakeEmailSender()

    await _worker(committed_db, sender, FakeClock(T0)).tick()

    assert sender.sent[0][1].subject == "VERIFICATION_REVOKED"


# --- concurrency ----------------------------------------------------------------------------


async def test_two_workers_send_fifty_rows_exactly_once_in_total(
    committed_db: CommittedDb,
) -> None:
    addresses = await _queue(committed_db, count=50)
    sender_a, sender_b = FakeEmailSender(delay=0.002), FakeEmailSender(delay=0.002)
    clock = FakeClock(T0)
    worker_a = _worker(committed_db, sender_a, clock, batch_size=5)
    worker_b = _worker(committed_db, sender_b, clock, batch_size=5)

    async def drain(worker: OutboxWorker) -> None:
        while (await worker.tick()).processed:
            pass

    outcomes = await run_concurrently(drain(worker_a), drain(worker_b))
    assert outcomes == [None, None]  # neither loop raised

    sent = sender_a.recipients + sender_b.recipients
    assert sorted(sent) == sorted(addresses)  # every row once, none twice
    assert sender_a.recipients and sender_b.recipients  # the work really was shared
    rows = await _rows(committed_db)
    assert [row.status for row in rows] == [EmailStatus.SENT] * 50
    assert {row.attempts for row in rows} == {1}


async def test_skip_locked_skips_a_row_another_transaction_holds(
    committed_db: CommittedDb,
) -> None:
    await _queue(committed_db, count=2)
    async with (
        committed_db.session() as holder,
        committed_db.session() as other,
        committed_db.session() as third,
        holder.begin(),
        other.begin(),
        third.begin(),
    ):
        first = await claim_next_due(holder, now=T0)
        assert first is not None
        second = await claim_next_due(other, now=T0)
        assert second is not None
        assert second.id != first.id
        assert await claim_next_due(third, now=T0) is None  # both rows are locked


# --- failures -------------------------------------------------------------------------------


async def test_a_temporary_failure_schedules_the_retry_with_backoff(
    committed_db: CommittedDb,
) -> None:
    await _queue(committed_db)
    sender = FakeEmailSender([TemporaryEmailError("try later", smtp_code=451)])

    result = await _worker(committed_db, sender, FakeClock(T0)).tick()

    assert result.processed == 1
    (row,) = await _rows(committed_db)
    assert row.status is EmailStatus.PENDING
    assert row.attempts == 1
    assert row.last_error == "TemporaryEmailError smtp_code=451: try later"
    delay = (row.next_attempt_at - T0).total_seconds()
    assert 30 * 0.8 <= delay <= 30 * 1.2


async def test_after_max_attempts_the_row_is_failed_with_the_last_error(
    committed_db: CommittedDb,
) -> None:
    await _queue(committed_db)
    clock = FakeClock(T0)
    sender = FakeEmailSender([TemporaryEmailError("down", smtp_code=421)] * 3)
    worker = _worker(committed_db, sender, clock, max_attempts=3)

    for expected_attempts in (1, 2, 3):
        await worker.tick()
        (row,) = await _rows(committed_db)
        assert row.attempts == expected_attempts
        clock.advance(hours=2)  # past any backoff

    assert row.status is EmailStatus.FAILED
    assert row.last_error is not None
    assert row.last_error.startswith("TemporaryEmailError smtp_code=421")
    await worker.tick()
    assert len(sender.errors) == 0  # no fourth send was tried


async def test_backoff_grows_with_each_attempt(committed_db: CommittedDb) -> None:
    await _queue(committed_db)
    clock = FakeClock(T0)
    sender = FakeEmailSender([TemporaryEmailError("down")] * 3)
    worker = _worker(committed_db, sender, clock)
    delays = []
    for _ in range(3):
        await worker.tick()
        (row,) = await _rows(committed_db)
        delays.append((row.next_attempt_at - clock.now).total_seconds())
        clock.now = row.next_attempt_at
    for delay, expected in zip(delays, (30, 60, 120), strict=True):
        assert expected * 0.8 <= delay <= expected * 1.2


async def test_a_permanent_failure_fails_the_row_after_one_attempt(
    committed_db: CommittedDb,
) -> None:
    await _queue(committed_db)
    sender = FakeEmailSender([PermanentEmailError("5.1.1 no such user", smtp_code=550)])

    await _worker(committed_db, sender, FakeClock(T0)).tick()

    (row,) = await _rows(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.FAILED, 1)
    assert row.last_error == "PermanentEmailError smtp_code=550: 5.1.1 no such user"


async def test_an_unexpected_sender_exception_is_retried_without_leaking_its_text(
    committed_db: CommittedDb,
) -> None:
    await _queue(committed_db)
    sender = FakeEmailSender([RuntimeError("secret detail aarav@ahduni.edu.in")])

    await _worker(committed_db, sender, FakeClock(T0)).tick()

    (row,) = await _rows(committed_db)
    assert (row.status, row.attempts, row.last_error) == (EmailStatus.PENDING, 1, "RuntimeError")


async def test_an_unknown_template_fails_at_once(
    committed_db: CommittedDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(render_module, "_RENDERERS", {})
    await _queue(committed_db)
    sender = FakeEmailSender()

    await _worker(committed_db, sender, FakeClock(T0)).tick()

    (row,) = await _rows(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.FAILED, 1)
    assert row.last_error is not None
    assert row.last_error.startswith("UnknownTemplateError")
    assert sender.sent == []


async def test_a_render_error_fails_at_once_and_keeps_only_its_class_if_unexpected(
    committed_db: CommittedDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_payload: object) -> object:
        raise KeyError("first_name")

    def invalid(_payload: object) -> object:
        raise EmailRenderError("payload is missing first_name")

    monkeypatch.setattr(
        render_module,
        "_RENDERERS",
        {
            EmailTemplate.VERIFICATION_APPROVED: broken,
            EmailTemplate.VERIFICATION_REVOKED: invalid,
        },
    )
    await _queue(committed_db, template=EmailTemplate.VERIFICATION_APPROVED, prefix="a")
    await _queue(committed_db, template=EmailTemplate.VERIFICATION_REVOKED, prefix="b")

    await _worker(committed_db, FakeEmailSender(), FakeClock(T0)).tick()

    rows = {row.to_email[0]: row for row in await _rows(committed_db)}
    assert rows["a"].status is EmailStatus.FAILED and rows["a"].last_error == "KeyError"
    assert rows["b"].status is EmailStatus.FAILED
    assert rows["b"].last_error == "EmailRenderError: payload is missing first_name"


async def test_a_quota_error_keeps_the_row_pending_uncounted_and_pauses_the_loop(
    committed_db: CommittedDb, caplog: pytest.LogCaptureFixture
) -> None:
    await _queue(committed_db, count=3)
    sender = FakeEmailSender([QuotaExceededError("5.4.5 quota", smtp_code=550)])
    caplog.set_level(logging.INFO)

    result = await _worker(committed_db, sender, FakeClock(T0), quota_pause_seconds=1800).tick()

    assert (result.processed, result.sleep_seconds) == (1, 1800)
    rows = await _rows(committed_db)
    assert [row.status for row in rows] == [EmailStatus.PENDING] * 3
    assert [row.attempts for row in rows] == [0, 0, 0]
    assert sender.sent == []  # the other two were not tried either
    deferred = [row for row in rows if row.next_attempt_at > T0]
    assert len(deferred) == 1
    assert deferred[0].next_attempt_at == T0 + timedelta(seconds=1800)
    paused = [r for r in caplog.records if r.getMessage() == "email.paused"]
    assert len(paused) == 1
    assert paused[0].levelno == logging.ERROR
    assert paused[0].__dict__["reason"] == "quota"
    assert paused[0].__dict__["smtp_code"] == 550


async def test_an_smtp_auth_failure_pauses_for_fifteen_minutes_at_critical(
    committed_db: CommittedDb, caplog: pytest.LogCaptureFixture
) -> None:
    await _queue(committed_db)
    sender = FakeEmailSender([SmtpAuthError("5.7.8 bad credentials", smtp_code=535)])
    caplog.set_level(logging.INFO)

    result = await _worker(committed_db, sender, FakeClock(T0)).tick()

    assert result.sleep_seconds == SMTP_AUTH_PAUSE_SECONDS == 900
    (row,) = await _rows(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.PENDING, 0)
    paused = [r for r in caplog.records if r.getMessage() == "email.paused"]
    assert paused[0].levelno == logging.CRITICAL
    assert paused[0].__dict__["reason"] == "smtp_auth"


async def test_the_smtp_password_never_reaches_last_error(committed_db: CommittedDb) -> None:
    password = "app-password-123"  # noqa: S105
    await _queue(committed_db)
    sender = FakeEmailSender([TemporaryEmailError(f"auth {password} rejected", smtp_code=454)])
    worker = OutboxWorker(
        _factory(committed_db),
        sender,
        make_settings(redact=(password,)),
        clock=FakeClock(T0),
    )

    await worker.tick()

    (row,) = await _rows(committed_db)
    assert row.last_error == "TemporaryEmailError smtp_code=454: auth [REDACTED] rejected"


# --- throttling -----------------------------------------------------------------------------


async def test_per_minute_limit_caps_the_first_minute(
    committed_db: CommittedDb, caplog: pytest.LogCaptureFixture
) -> None:
    await _queue(committed_db, count=12)
    clock, sender = FakeClock(T0), FakeEmailSender()
    worker = _worker(committed_db, sender, clock, max_per_minute=5)
    caplog.set_level(logging.INFO)

    assert (await worker.tick()).processed == 5
    clock.advance(seconds=10)
    throttled = await worker.tick()

    assert throttled.processed == 0
    assert throttled.sleep_seconds == 5
    assert len(sender.sent) == 5
    messages = [r for r in caplog.records if r.getMessage() == "email.throttled"]
    assert [r.__dict__["waiting"] for r in messages] == [7]

    await worker.tick()  # throttled again within 10 minutes: not logged again
    assert len([r for r in caplog.records if r.getMessage() == "email.throttled"]) == 1

    clock.advance(seconds=61)  # the minute window has passed
    assert (await worker.tick()).processed == 5


async def test_daily_limit_counts_rows_already_sent_in_the_last_24_hours(
    committed_db: CommittedDb,
) -> None:
    async with committed_db.session() as session:
        for i in range(9):
            await session.execute(
                text(
                    "INSERT INTO email_outbox (to_email, template, status, attempts, sent_at) "
                    "VALUES (:to, 'VERIFICATION_APPROVED', 'SENT', 1, :sent_at)"
                ),
                {"to": f"old{i}@ahduni.edu.in", "sent_at": T0 - timedelta(hours=3)},
            )
        await session.commit()
    await _queue(committed_db, count=4)
    sender = FakeEmailSender()

    result = await _worker(committed_db, sender, FakeClock(T0), daily_limit=10).tick()

    assert result.processed == 1
    assert len(sender.sent) == 1
    pending = [row for row in await _rows(committed_db) if row.status is EmailStatus.PENDING]
    assert len(pending) == 3


# --- order and shutdown ---------------------------------------------------------------------


async def test_templates_are_sent_in_priority_order(committed_db: CommittedDb) -> None:
    clock = FakeClock(T0)
    # Queued in the opposite order, the most urgent one last and later than the others.
    for offset, template in enumerate(
        [
            EmailTemplate.VERIFICATION_EXPIRING,
            EmailTemplate.VERIFICATION_APPROVED,
            EmailTemplate.VERIFICATION_REVOKED,
            EmailTemplate.BOOKING_CANCELLED_BY_ADMIN,
        ]
    ):
        await _queue(
            committed_db,
            template=template,
            due=T0 - timedelta(minutes=10 - offset),
            prefix=template.value.lower(),
        )
    sender = FakeEmailSender()

    await _worker(committed_db, sender, clock).tick()

    assert [subject for _, message in sender.sent for subject in [message.subject]] == [
        "BOOKING_CANCELLED_BY_ADMIN",
        "VERIFICATION_REVOKED",
        "VERIFICATION_APPROVED",
        "VERIFICATION_EXPIRING",
    ]


async def test_within_a_template_the_oldest_due_row_goes_first(committed_db: CommittedDb) -> None:
    await _queue(committed_db, due=T0 - timedelta(minutes=1), prefix="newer")
    await _queue(committed_db, due=T0 - timedelta(minutes=9), prefix="older")
    sender = FakeEmailSender()

    await _worker(committed_db, sender, FakeClock(T0)).tick()

    assert sender.recipients == ["older0@ahduni.edu.in", "newer0@ahduni.edu.in"]


async def test_stopping_during_a_send_finishes_that_email_then_exits(
    committed_db: CommittedDb,
) -> None:
    await _queue(committed_db, count=3)
    sender = FakeEmailSender()
    sender.gate = asyncio.Event()
    stop = asyncio.Event()
    worker = OutboxWorker(
        _factory(committed_db), sender, make_settings(), clock=FakeClock(T0), stop_event=stop
    )

    task = asyncio.create_task(worker.run())
    await asyncio.wait_for(sender.started.wait(), timeout=10)
    stop.set()  # SIGTERM arrives while the first email is being sent
    assert not task.done()
    sender.gate.set()
    await asyncio.wait_for(task, timeout=10)

    assert len(sender.sent) == 1  # the one in flight finished, no new one was started
    rows = await _rows(committed_db)
    assert sorted(row.status for row in rows) == [
        EmailStatus.PENDING,
        EmailStatus.PENDING,
        EmailStatus.SENT,
    ]


async def test_logs_never_contain_the_recipient_or_the_payload(
    committed_db: CommittedDb, caplog: pytest.LogCaptureFixture
) -> None:
    async with committed_db.session() as session:
        await enqueue_email(
            session,
            to_email="Private.Person@ahduni.edu.in",
            template=EmailTemplate.VERIFICATION_APPROVED,
            payload={"first_name": "Privatename"},
        )
        await session.commit()
    sender = FakeEmailSender([TemporaryEmailError("x", smtp_code=451), None])
    clock = FakeClock(T0)
    worker = _worker(committed_db, sender, clock)
    caplog.set_level(logging.DEBUG)

    await worker.tick()
    clock.advance(hours=1)
    await worker.tick()

    names = [r.getMessage() for r in caplog.records if r.name.startswith("app.worker")]
    assert names == ["email.retry_scheduled", "email.sent"]
    dumped = " ".join(str(r.__dict__) + r.getMessage() for r in caplog.records)
    assert "private.person" not in dumped.lower()
    assert "Privatename" not in dumped


# --- enqueue --------------------------------------------------------------------------------


async def test_a_rolled_back_transaction_leaves_no_outbox_row(committed_db: CommittedDb) -> None:
    async with committed_db.session() as session:
        email = await enqueue_email(
            session,
            to_email="Mixed.Case@ahduni.edu.in",
            template=EmailTemplate.VERIFICATION_APPROVED,
            payload={},
        )
        assert email.to_email == "mixed.case@ahduni.edu.in"
        assert email.status is EmailStatus.PENDING
        await session.rollback()

    assert await _rows(committed_db) == []


async def test_the_sent_at_partial_index_exists(migrated_engine: AsyncEngine) -> None:
    async with migrated_engine.connect() as conn:
        definition = (
            await conn.execute(
                text("SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_email_outbox_sent_at'")
            )
        ).scalar_one()
    assert definition.endswith("(sent_at) WHERE ((status)::text = 'SENT'::text)")
