"""Attacks on the email outbox worker against real PostgreSQL (#74).

Hostile sender errors, crashes and hangs mid-send, the throttle windows to the microsecond, real
signals and log contents. Every test commits for real (``committed_db``); the sender is a fake.
"""

import asyncio
import io
import logging
import os
import random
import signal
import sys
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.logging import JsonFormatter, RedactionFilter
from app.models import EmailOutbox
from app.models.enums import EmailStatus, EmailTemplate
from app.repositories import email_outbox as outbox_repo
from app.repositories.email_outbox import enqueue_email
from app.services.email.sender import (
    PermanentEmailError,
    QuotaExceededError,
    SmtpAuthError,
    TemporaryEmailError,
)
from app.worker import outbox as outbox_module
from app.worker.outbox import OutboxWorker
from app.worker.runner import install_signal_handlers, run_worker
from tests.conftest import CommittedDb, make_test_config
from tests.fake_email import FakeClock, FakeEmailSender, make_settings, stub_renderers  # noqa: F401

pytestmark = [pytest.mark.db, pytest.mark.slow, pytest.mark.usefixtures("stub_renderers")]

T0 = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def _factory(db: CommittedDb) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(db.engine, expire_on_commit=False)


async def _queue(db: CommittedDb, *, count: int = 1, prefix: str = "student") -> list[str]:
    addresses = [f"{prefix}{i}@ahduni.edu.in" for i in range(count)]
    async with db.session() as session:
        for i, address in enumerate(addresses):
            email = await enqueue_email(
                session,
                to_email=address,
                template=EmailTemplate.VERIFICATION_APPROVED,
                payload={"first_name": "Privatename"},
            )
            email.next_attempt_at = T0
            email.created_at = T0.replace(microsecond=i)
        await session.commit()
    return addresses


async def _rows(db: CommittedDb) -> list[EmailOutbox]:
    async with db.session() as session:
        result = await session.execute(select(EmailOutbox).order_by(EmailOutbox.created_at))
        return list(result.scalars())


def _worker(
    db: CommittedDb,
    sender: FakeEmailSender,
    clock: FakeClock,
    *,
    rng: random.Random | None = None,
    stop: asyncio.Event | None = None,
    **settings: object,
) -> OutboxWorker:
    return OutboxWorker(
        _factory(db), sender, make_settings(**settings), clock=clock, rng=rng, stop_event=stop
    )


async def _insert_rows(
    db: CommittedDb, *, count: int, sent_at: datetime, status: str = "SENT"
) -> None:
    """Rows written as an earlier worker run would have left them (raw SQL, any status)."""
    async with db.session() as session:
        for i in range(count):
            await session.execute(
                text(
                    "INSERT INTO email_outbox "
                    "(to_email, template, status, attempts, sent_at, next_attempt_at) "
                    "VALUES (:to, 'VERIFICATION_APPROVED', :status, 1, :sent_at, :later)"
                ),
                {
                    "to": f"old-{status.lower()}{i}@ahduni.edu.in",
                    "status": status,
                    "sent_at": sent_at,
                    "later": T0 + timedelta(days=1),  # a PENDING one is not due in the test
                },
            )
        await session.commit()


class _FixedJitter(random.Random):
    def __init__(self, value: float) -> None:
        super().__init__(0)
        self.value = value

    def uniform(self, a: float, b: float) -> float:
        return self.value


# --- hostile error text ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "status", "attempts"),
    [
        (PermanentEmailError("5.1.1 bad\x00reply", smtp_code=550), EmailStatus.FAILED, 1),
        (TemporaryEmailError("4.3.0 try\x00later", smtp_code=451), EmailStatus.PENDING, 1),
        (QuotaExceededError("5.4.5 quota\x00", smtp_code=550), EmailStatus.PENDING, 0),
    ],
    ids=["permanent", "temporary", "quota"],
)
async def test_a_nul_in_the_server_reply_is_recorded_not_a_poison_row(
    committed_db: CommittedDb, error: Exception, status: EmailStatus, attempts: int
) -> None:
    # PostgreSQL TEXT cannot hold NUL. If last_error kept it, the row update would fail, the
    # row would stay due with its attempts unchanged and be sent again on every tick, forever.
    await _queue(committed_db)
    sender = FakeEmailSender([error])

    result = await _worker(committed_db, sender, FakeClock(T0)).tick()

    assert result.processed == 1
    (row,) = await _rows(committed_db)
    assert (row.status, row.attempts) == (status, attempts)
    assert row.last_error is not None
    assert "\x00" not in row.last_error


# --- a send that outlasts the claim transaction ----------------------------------------------


async def test_a_send_slower_than_the_idle_transaction_timeout_is_a_counted_temporary_failure(
    committed_db: CommittedDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The worker connects as the app role, whose idle_in_transaction_session_timeout is 30 s
    # (security.md), and the claim transaction sits idle while the email is sent. A send that
    # outlasted it would lose the row update: no attempt counted, and the email sent again on
    # every tick. Scaled down here: the database gives up after 1.5 s, the send needs 3 s.
    monkeypatch.setattr(outbox_module, "SEND_TIMEOUT_SECONDS", 0.5)
    await _queue(committed_db)
    engine = create_async_engine(
        committed_db.engine.url,
        poolclass=NullPool,
        connect_args={"server_settings": {"idle_in_transaction_session_timeout": "1500"}},
    )
    sender = FakeEmailSender(delay=3)
    worker = OutboxWorker(
        async_sessionmaker(engine, expire_on_commit=False),
        sender,
        make_settings(),
        clock=FakeClock(T0),
    )
    try:
        result = await worker.tick()
    finally:
        await engine.dispose()

    assert result.processed == 1
    (row,) = await _rows(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.PENDING, 1)
    assert row.last_error == "TemporaryEmailError: The send did not finish within 0.5 seconds."
    assert row.next_attempt_at > T0  # backoff applies like any temporary failure
    assert sender.sent == []  # the fake was cut off before it finished


# --- retries: exact schedule and limits ------------------------------------------------------


@pytest.mark.parametrize(
    ("jitter", "delays"),
    [
        (0.2, [36, 72, 144, 288, 576, 1152, 2304]),
        (-0.2, [24, 48, 96, 192, 384, 768, 1536]),
    ],
)
async def test_the_retry_schedule_is_exact_and_the_eighth_failure_is_final(
    committed_db: CommittedDb, jitter: float, delays: list[int]
) -> None:
    await _queue(committed_db)
    clock = FakeClock(T0)
    sender = FakeEmailSender([TemporaryEmailError("4.3.0 busy", smtp_code=451)] * 9)
    worker = _worker(committed_db, sender, clock, rng=_FixedJitter(jitter), max_attempts=8)

    for attempt, delay in enumerate(delays, start=1):
        assert (await worker.tick()).processed == 1
        (row,) = await _rows(committed_db)
        assert (row.status, row.attempts) == (EmailStatus.PENDING, attempt)
        assert row.next_attempt_at == clock.now + timedelta(seconds=delay)
        clock.now = row.next_attempt_at - timedelta(microseconds=1)
        assert (await worker.tick()).processed == 0  # not due a microsecond early
        clock.now = row.next_attempt_at  # due exactly at next_attempt_at

    assert (await worker.tick()).processed == 1
    (row,) = await _rows(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.FAILED, 8)
    clock.advance(days=30)
    assert (await worker.tick()).processed == 0  # FAILED is terminal: no ninth try
    assert len(sender.errors) == 1


async def test_with_one_attempt_allowed_the_first_temporary_failure_is_final(
    committed_db: CommittedDb,
) -> None:
    await _queue(committed_db)
    sender = FakeEmailSender([TemporaryEmailError("4.3.0 busy", smtp_code=451)])

    await _worker(committed_db, sender, FakeClock(T0), max_attempts=1).tick()

    (row,) = await _rows(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.FAILED, 1)


async def test_quota_and_auth_pauses_between_failures_never_use_up_attempts(
    committed_db: CommittedDb,
) -> None:
    await _queue(committed_db)
    clock = FakeClock(T0)
    sender = FakeEmailSender(
        [
            TemporaryEmailError("4.3.0 busy", smtp_code=451),
            QuotaExceededError("5.4.5 quota", smtp_code=550),
            SmtpAuthError("bad login", smtp_code=535),
            SmtpAuthError("bad login", smtp_code=535),
            TemporaryEmailError("4.3.0 busy", smtp_code=451),
        ]
    )
    worker = _worker(committed_db, sender, clock, max_attempts=3)

    observed = []
    for _ in range(5):
        await worker.tick()
        (row,) = await _rows(committed_db)
        observed.append((row.status, row.attempts))
        clock.now = row.next_attempt_at

    assert observed == [
        (EmailStatus.PENDING, 1),
        (EmailStatus.PENDING, 1),  # quota: not an attempt
        (EmailStatus.PENDING, 1),  # auth: not an attempt
        (EmailStatus.PENDING, 1),
        (EmailStatus.PENDING, 2),
    ]


# --- throttling: the windows to the microsecond ----------------------------------------------


@pytest.mark.parametrize(
    ("age", "expected"),
    [
        (timedelta(seconds=60), 5),  # exactly a minute ago: outside the window
        (timedelta(seconds=60) - timedelta(microseconds=1), 0),  # just inside
        (timedelta(seconds=1), 0),
    ],
)
async def test_the_per_minute_window_is_the_last_sixty_seconds_exactly(
    committed_db: CommittedDb, age: timedelta, expected: int
) -> None:
    await _insert_rows(committed_db, count=5, sent_at=T0 - age)
    await _queue(committed_db, count=6)
    sender = FakeEmailSender()

    result = await _worker(committed_db, sender, FakeClock(T0), max_per_minute=5).tick()

    assert result.processed == len(sender.sent) == expected


@pytest.mark.parametrize(
    ("age", "expected"),
    [
        (timedelta(hours=24), 5),  # exactly 24 hours ago: outside the rolling window
        (timedelta(hours=24) - timedelta(microseconds=1), 0),
        (timedelta(hours=23), 0),
    ],
)
async def test_the_daily_window_is_the_last_24_hours_exactly(
    committed_db: CommittedDb, age: timedelta, expected: int
) -> None:
    await _insert_rows(committed_db, count=5, sent_at=T0 - age)
    await _queue(committed_db, count=6)
    sender = FakeEmailSender()

    result = await _worker(committed_db, sender, FakeClock(T0), daily_limit=5).tick()

    assert result.processed == len(sender.sent) == expected


async def test_the_minute_limit_holds_across_back_to_back_ticks(committed_db: CommittedDb) -> None:
    await _queue(committed_db, count=12)
    clock, sender = FakeClock(T0), FakeEmailSender()
    worker = _worker(committed_db, sender, clock, max_per_minute=5, batch_size=2)

    sent_per_tick = []
    for _ in range(6):
        sent_per_tick.append((await worker.tick()).processed)
        clock.advance(seconds=1)

    assert sent_per_tick == [2, 2, 1, 0, 0, 0]  # never more than 5 in any 60 s


async def test_a_used_up_budget_with_nothing_waiting_logs_nothing(
    committed_db: CommittedDb, caplog: pytest.LogCaptureFixture
) -> None:
    await _insert_rows(committed_db, count=1, sent_at=T0 - timedelta(seconds=1))
    caplog.set_level(logging.DEBUG)

    result = await _worker(committed_db, FakeEmailSender(), FakeClock(T0), max_per_minute=1).tick()

    assert (result.processed, result.sleep_seconds) == (0, 5)
    assert not [r for r in caplog.records if r.getMessage() == "email.throttled"]


async def test_only_sent_rows_use_up_the_budget(committed_db: CommittedDb) -> None:
    for status in ("FAILED", "PENDING"):
        await _insert_rows(committed_db, count=5, sent_at=T0 - timedelta(seconds=1), status=status)
    await _queue(committed_db, count=3)
    sender = FakeEmailSender()

    result = await _worker(
        committed_db, sender, FakeClock(T0), max_per_minute=5, daily_limit=5
    ).tick()

    assert result.processed == 3


# --- a worker that dies or hangs mid-send ---------------------------------------------------


async def test_a_worker_killed_mid_send_releases_the_row_to_another_worker(
    committed_db: CommittedDb,
) -> None:
    await _queue(committed_db)
    clock = FakeClock(T0)
    dying = FakeEmailSender()
    dying.gate = asyncio.Event()
    dying_tick = asyncio.create_task(_worker(committed_db, dying, clock).tick())
    await asyncio.wait_for(dying.started.wait(), timeout=10)

    # The process dies: PostgreSQL ends its session and releases the row lock with it.
    async with committed_db.session() as admin:
        (pid,) = (
            await admin.execute(
                text(
                    "SELECT pid FROM pg_stat_activity WHERE state = 'idle in transaction' "
                    "AND query ILIKE '%FOR UPDATE SKIP LOCKED%'"
                )
            )
        ).scalars()
        terminated = await admin.execute(text("SELECT pg_terminate_backend(:p, 5000)"), {"p": pid})
        assert terminated.scalar_one() is True  # waited until the session was really gone
        await admin.commit()

    survivor = FakeEmailSender()
    assert (await _worker(committed_db, survivor, clock).tick()).processed == 1

    dying.gate.set()  # the dead worker's send "finishes", but its row update is gone
    with pytest.raises(DBAPIError):
        await dying_tick
    (row,) = await _rows(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.SENT, 1)
    assert survivor.recipients == ["student0@ahduni.edu.in"]
    # At-least-once: the email in flight when the worker died may have gone out too.
    assert dying.recipients == ["student0@ahduni.edu.in"]


async def test_a_hung_send_holds_only_its_own_row(committed_db: CommittedDb) -> None:
    addresses = await _queue(committed_db, count=4)
    clock = FakeClock(T0)
    hung = FakeEmailSender()
    hung.gate = asyncio.Event()
    hung_tick = asyncio.create_task(_worker(committed_db, hung, clock, batch_size=1).tick())
    await asyncio.wait_for(hung.started.wait(), timeout=10)

    other = FakeEmailSender()
    result = await _worker(committed_db, other, clock).tick()

    assert result.processed == 3  # the other worker skipped the held row, not waited for it
    hung.gate.set()
    await hung_tick
    assert sorted(hung.recipients + other.recipients) == sorted(addresses)
    assert {row.status for row in await _rows(committed_db)} == {EmailStatus.SENT}


# --- shutdown on a real signal --------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals; the worker runs on Linux")
async def test_a_real_sigterm_during_a_send_finishes_that_email_and_loses_nothing(
    committed_db: CommittedDb,
) -> None:
    await _queue(committed_db, count=3)
    sender = FakeEmailSender()
    sender.gate = asyncio.Event()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    install_signal_handlers(stop)
    try:
        run = asyncio.create_task(_worker(committed_db, sender, FakeClock(T0), stop=stop).run())
        await asyncio.wait_for(sender.started.wait(), timeout=10)
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(stop.wait(), timeout=5)
        assert not run.done()  # the email in flight is not abandoned
        sender.gate.set()
        await asyncio.wait_for(run, timeout=10)
    finally:
        for signum in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(signum)

    rows = await _rows(committed_db)
    assert [(row.status, row.attempts) for row in rows] == [
        (EmailStatus.SENT, 1),
        (EmailStatus.PENDING, 0),
        (EmailStatus.PENDING, 0),
    ]
    assert len(sender.sent) == 1


async def test_a_stop_during_a_long_pause_ends_the_loop_at_once(committed_db: CommittedDb) -> None:
    await _queue(committed_db)
    sender = FakeEmailSender([QuotaExceededError("5.4.5 quota", smtp_code=550)])
    stop = asyncio.Event()
    run = asyncio.create_task(
        _worker(committed_db, sender, FakeClock(T0), stop=stop, quota_pause_seconds=3600).run()
    )
    await asyncio.wait_for(sender.started.wait(), timeout=10)
    await asyncio.sleep(0.2)  # now in the hour-long pause

    stop.set()
    await asyncio.wait_for(run, timeout=2)

    (row,) = await _rows(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.PENDING, 0)


# --- logs ------------------------------------------------------------------------------------


async def test_no_worker_log_line_carries_a_recipient_payload_or_password(
    committed_db: CommittedDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    password = "app-password-zz9-q"  # noqa: S105
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactionFilter())
    worker_logger = logging.getLogger("app.worker")
    old_level = worker_logger.level
    worker_logger.addHandler(handler)
    worker_logger.setLevel(logging.DEBUG)
    try:
        await _queue(committed_db, count=5, prefix="private.person")
        clock = FakeClock(T0)
        sender = FakeEmailSender(
            [
                None,
                TemporaryEmailError(f"4.3.0 busy private.person1 {password}", smtp_code=451),
                PermanentEmailError("5.1.1 <private.person2@ahduni.edu.in> unknown", smtp_code=550),
                QuotaExceededError(f"5.4.5 quota for private.person3 {password}", smtp_code=550),
                SmtpAuthError(f"535 rejected {password}", smtp_code=535),
            ]
        )
        worker = _worker(committed_db, sender, clock, max_per_minute=100, redact=(password,))
        for _ in range(4):
            await worker.tick()
            clock.advance(seconds=1)
        await _queue(committed_db, count=1, prefix="private.person9")
        throttled = _worker(committed_db, FakeEmailSender(), clock, max_per_minute=1)
        await throttled.tick()

        # A database error while recording the outcome: its text quotes the whole failing row.
        def corrupt(email: EmailOutbox, *, now: datetime) -> None:
            email.attempts = -1  # violates ck_email_outbox_attempts_non_negative

        monkeypatch.setattr(outbox_repo, "mark_sent", corrupt)
        clock.advance(hours=2)
        stop = asyncio.Event()
        run = asyncio.create_task(_worker(committed_db, FakeEmailSender(), clock, stop=stop).run())
        for _ in range(100):
            if "email.tick_failed" in stream.getvalue():
                break
            await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(run, timeout=5)
    finally:
        worker_logger.removeHandler(handler)
        worker_logger.setLevel(old_level)

    output = stream.getvalue()
    for event in (
        "email.sent",
        "email.retry_scheduled",
        "email.failed",
        "email.paused",
        "email.throttled",
        "email.tick_failed",
    ):
        assert f'"msg": "{event}"' in output
    assert "ck_email_outbox_attempts_non_negative" in output  # the constraint name is kept
    assert "private.person" not in output
    assert "Privatename" not in output
    assert password not in output


# --- wiring ---------------------------------------------------------------------------------


async def test_run_worker_sends_due_email_with_the_real_clock_until_stopped(
    committed_db: CommittedDb,
) -> None:
    async with committed_db.session() as session:
        await enqueue_email(
            session,
            to_email="student@ahduni.edu.in",
            template=EmailTemplate.VERIFICATION_APPROVED,
            payload={},
        )  # due now, by the real clock
        await session.commit()
    stop = asyncio.Event()

    class _StopAfterOne(FakeEmailSender):
        async def send(self, to_email: str, message: object) -> None:
            await super().send(to_email, message)  # type: ignore[arg-type]
            stop.set()

    sender = _StopAfterOne()
    await asyncio.wait_for(
        run_worker(committed_db.engine, sender, make_test_config(), stop), timeout=10
    )

    (row,) = await _rows(committed_db)
    assert (row.status, row.attempts) == (EmailStatus.SENT, 1)
    assert sender.recipients == ["student@ahduni.edu.in"]
