"""The email outbox loop (#74, ADR-005): claims due rows and sends them, at least once.

Each tick reads the send budget from the database, then handles up to that many emails, **one
transaction per email**: claim the next due row (``FOR UPDATE SKIP LOCKED``), render it, send it,
record the outcome, commit. The row lock is held while the email is sent, so two workers never
send the same row. A crash between the send and the commit makes the one email in flight go out
again: delivery is at-least-once, never silently lost.

Logs carry ``outbox_id``, ``template``, ``attempts`` and ``smtp_code``; never the recipient, the
payload or the body (logging.md). ``last_error`` holds the exception class, the SMTP code and at
most 1,000 characters of the server's message with the SMTP password removed.
"""

import asyncio
import contextlib
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import AppConfig
from app.core.time import now_utc
from app.models.email_outbox import EmailOutbox
from app.repositories import email_outbox as outbox_repo
from app.services.email.render import EmailRenderError, render
from app.services.email.sender import (
    EmailSender,
    EmailSendError,
    PermanentEmailError,
    QuotaExceededError,
    SmtpAuthError,
    TemporaryEmailError,
)

logger = logging.getLogger(__name__)

SMTP_AUTH_PAUSE_SECONDS = 15 * 60
# Longest one send may take. The claim transaction sits idle while the email is sent, and the app
# role ends a transaction idle for 30 s (security.md, idle_in_transaction_session_timeout): a send
# that outlasted it would lose the row update. It also keeps a stop within the 15 s shutdown window.
SEND_TIMEOUT_SECONDS = 10.0
THROTTLE_LOG_INTERVAL = timedelta(minutes=10)
LAST_ERROR_MAX_CHARS = 1000
JITTER_FRACTION = 0.2
_MAX_BACKOFF_EXPONENT = 30
_REDACTED = "[REDACTED]"


@dataclass(frozen=True)
class OutboxSettings:
    """Tuning knobs of the loop (``EMAIL_*`` in ``AppConfig``)."""

    poll_interval_seconds: float = 5
    batch_size: int = 10
    max_per_minute: int = 20
    daily_limit: int = 400
    max_attempts: int = 8
    backoff_base_seconds: float = 30
    backoff_max_seconds: float = 3600
    quota_pause_seconds: float = 3600
    # Secrets (the SMTP password) removed from ``last_error`` before it is stored.
    redact: tuple[str, ...] = field(default=(), repr=False)

    @classmethod
    def from_config(cls, config: AppConfig) -> "OutboxSettings":
        """Build the settings from the environment-backed ``AppConfig``."""
        secrets: tuple[str, ...] = ()
        if config.SMTP_PASSWORD is not None:
            secrets = (config.SMTP_PASSWORD.get_secret_value(),)
        return cls(
            poll_interval_seconds=config.EMAIL_POLL_INTERVAL_SECONDS,
            batch_size=config.EMAIL_BATCH_SIZE,
            max_per_minute=config.EMAIL_MAX_PER_MINUTE,
            daily_limit=config.EMAIL_DAILY_LIMIT,
            max_attempts=config.EMAIL_MAX_ATTEMPTS,
            backoff_base_seconds=config.EMAIL_BACKOFF_BASE_SECONDS,
            backoff_max_seconds=config.EMAIL_BACKOFF_MAX_SECONDS,
            quota_pause_seconds=config.EMAIL_QUOTA_PAUSE_SECONDS,
            redact=secrets,
        )


def backoff_seconds(
    attempts: int, *, base: float, maximum: float, rng: random.Random | None = None
) -> float:
    """Delay before the next try after ``attempts`` failed attempts (1-based).

    ``min(maximum, base * 2**(attempts - 1))`` with +/-20 % random jitter.
    """
    exponent = min(max(attempts - 1, 0), _MAX_BACKOFF_EXPONENT)
    delay = min(maximum, base * 2**exponent)
    jitter = (rng or random).uniform(-JITTER_FRACTION, JITTER_FRACTION)
    return float(delay * (1 + jitter))


def send_budget(settings: OutboxSettings, counts: outbox_repo.SentCounts) -> int:
    """How many emails may be sent now (never negative)."""
    return max(
        0,
        min(
            settings.batch_size,
            settings.max_per_minute - counts.last_minute,
            settings.daily_limit - counts.last_24h,
        ),
    )


def format_last_error(exc: BaseException, *, redact: tuple[str, ...] = ()) -> str:
    """The text stored in ``last_error``: class, SMTP code, then a redacted, truncated message.

    Only errors the code owns (``EmailSendError``, ``EmailRenderError``) contribute their message;
    any other exception contributes its class name alone, because its text may quote data.
    """
    name = type(exc).__name__
    if isinstance(exc, EmailSendError):
        code = f" smtp_code={exc.smtp_code}" if exc.smtp_code is not None else ""
        return f"{name}{code}: {_clean(str(exc), redact)}"
    if isinstance(exc, EmailRenderError):
        return f"{name}: {_clean(str(exc), redact)}"
    return name


def _clean(message: str, redact: tuple[str, ...]) -> str:
    # PostgreSQL text cannot hold NUL, and asyncpg cannot encode lone surrogates: either would
    # make the row update fail, leaving the row due to be sent again with no attempt counted.
    # Removed first, so a NUL inside a secret cannot hide it from the redaction below.
    message = message.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    # Redact before truncating, so a secret cut in half by the limit cannot survive.
    for secret in redact:
        if secret:
            message = message.replace(secret, _REDACTED)
    return message[:LAST_ERROR_MAX_CHARS]


@dataclass(frozen=True)
class _Event:
    """A log line to write once the row's transaction has committed."""

    name: str
    level: int
    fields: dict[str, object]


@dataclass(frozen=True)
class _Processed:
    """Result of handling one claimed row. ``pause_seconds`` > 0 means the loop must pause."""

    event: _Event
    pause_seconds: float = 0


@dataclass(frozen=True)
class TickResult:
    """What one tick did. ``sleep_seconds`` is how long to wait before the next one (0: now)."""

    processed: int
    sleep_seconds: float


class OutboxWorker:
    """Sends due ``email_outbox`` rows. Safe to run several instances against one database."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        sender: EmailSender,
        settings: OutboxSettings,
        *,
        clock: Callable[[], datetime] = now_utc,
        rng: random.Random | None = None,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._sender = sender
        self._settings = settings
        self._clock = clock
        self._rng = rng
        self._stop = stop_event or asyncio.Event()
        self._last_throttle_log: datetime | None = None

    async def run(self) -> None:
        """Loop until the stop event is set; the email in flight always finishes first."""
        while not self._stop.is_set():
            try:
                result = await self.tick()
            except Exception:
                # Database trouble must not kill the worker; the rows are still PENDING.
                logger.exception("email.tick_failed")
                result = TickResult(0, self._settings.poll_interval_seconds)
            if result.sleep_seconds > 0:
                await self._sleep(result.sleep_seconds)

    async def tick(self) -> TickResult:
        """Send up to the current budget of due emails and say how long to wait afterwards."""
        settings = self._settings
        now = self._clock()
        async with self._session_factory() as session:
            counts = await outbox_repo.count_sent(session, now=now)
            budget = send_budget(settings, counts)
            waiting = await outbox_repo.count_due(session, now=now) if budget == 0 else 0
        if budget == 0:
            self._log_throttled(waiting, now)
            return TickResult(0, settings.poll_interval_seconds)

        processed = 0
        while processed < budget and not self._stop.is_set():
            outcome = await self._process_one()
            if outcome is None:
                return TickResult(processed, settings.poll_interval_seconds)
            processed += 1
            _emit(outcome.event)
            if outcome.pause_seconds > 0:
                return TickResult(processed, outcome.pause_seconds)
        # Batch done: go straight back for the next one (the budget is re-read).
        return TickResult(processed, 0)

    async def _process_one(self) -> _Processed | None:
        """Claim, send and record one email in one transaction; ``None`` if nothing is due."""
        async with self._session_factory() as session, session.begin():
            email = await outbox_repo.claim_next_due(session, now=self._clock())
            if email is None:
                return None
            return await self._deliver(email)
        # Leaving the block commits the row update and releases the lock.

    async def _deliver(self, email: EmailOutbox) -> _Processed:
        try:
            message = render(email.template, email.payload)
        except Exception as exc:
            # Render errors are permanent: retrying the same payload cannot succeed.
            return self._fail(email, exc)
        deadline = asyncio.timeout(SEND_TIMEOUT_SECONDS)
        try:
            async with deadline:
                await self._sender.send(email.to_email, message)
        except QuotaExceededError as exc:
            return self._pause(email, exc, "quota", self._settings.quota_pause_seconds)
        except SmtpAuthError as exc:
            return self._pause(email, exc, "smtp_auth", SMTP_AUTH_PAUSE_SECONDS)
        except PermanentEmailError as exc:
            return self._fail(email, exc)
        except Exception as exc:
            # Typed temporary errors and anything unexpected (connection reset, bug): retry. A send
            # cut off by the deadline is temporary too (it may still have gone out: at-least-once).
            error: Exception = _send_timed_out() if deadline.expired() else exc
            return self._retry_or_fail(email, error)
        outbox_repo.mark_sent(email, now=self._clock())
        return _Processed(_Event("email.sent", logging.INFO, _fields(email)))

    def _retry_or_fail(self, email: EmailOutbox, exc: Exception) -> _Processed:
        attempts = email.attempts + 1
        if attempts >= self._settings.max_attempts:
            return self._fail(email, exc)
        delay = backoff_seconds(
            attempts,
            base=self._settings.backoff_base_seconds,
            maximum=self._settings.backoff_max_seconds,
            rng=self._rng,
        )
        outbox_repo.mark_retry(
            email,
            next_attempt_at=self._clock() + timedelta(seconds=delay),
            error=format_last_error(exc, redact=self._settings.redact),
        )
        fields = _fields(email, exc) | {"retry_in_seconds": round(delay)}
        return _Processed(_Event("email.retry_scheduled", logging.WARNING, fields))

    def _fail(self, email: EmailOutbox, exc: Exception) -> _Processed:
        outbox_repo.mark_failed(email, error=format_last_error(exc, redact=self._settings.redact))
        return _Processed(_Event("email.failed", logging.ERROR, _fields(email, exc)))

    def _pause(
        self, email: EmailOutbox, exc: EmailSendError, reason: str, seconds: float
    ) -> _Processed:
        now = self._clock()
        outbox_repo.defer(
            email,
            until=now + timedelta(seconds=seconds),
            error=format_last_error(exc, redact=self._settings.redact),
        )
        level = logging.ERROR if reason == "quota" else logging.CRITICAL
        fields = _fields(email, exc) | {"reason": reason, "pause_seconds": round(seconds)}
        return _Processed(_Event("email.paused", level, fields), pause_seconds=seconds)

    def _log_throttled(self, waiting: int, now: datetime) -> None:
        if waiting == 0:
            return
        last = self._last_throttle_log
        if last is None or now - last >= THROTTLE_LOG_INTERVAL:
            self._last_throttle_log = now
            logger.warning("email.throttled", extra={"waiting": waiting})

    async def _sleep(self, seconds: float) -> None:
        """Sleep, waking early when the stop event is set."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)


def _send_timed_out() -> TemporaryEmailError:
    return TemporaryEmailError(f"The send did not finish within {SEND_TIMEOUT_SECONDS:g} seconds.")


def _fields(email: EmailOutbox, exc: Exception | None = None) -> dict[str, object]:
    fields: dict[str, object] = {
        "outbox_id": str(email.id),
        "template": email.template.value,
        "attempts": email.attempts,
    }
    if isinstance(exc, EmailSendError) and exc.smtp_code is not None:
        fields["smtp_code"] = exc.smtp_code
    return fields


def _emit(event: _Event) -> None:
    logger.log(event.level, event.name, extra=event.fields)
