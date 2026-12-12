"""Wires the worker process: engine, sender, signal handling and the loops (#74).

``python -m app.worker`` calls ``main()``. The outbox loop and (with #78) the daily-job scheduler
loop run together in one ``TaskGroup`` and stop together when SIGTERM or SIGINT arrives. The
process has no HTTP port.
"""

import asyncio
import logging
import signal

from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import AppConfig, get_config
from app.core.logging import configure_logging
from app.db.session import create_engine, create_session_factory
from app.services.email.sender import ConsoleEmailSender, EmailSender
from app.worker.outbox import OutboxSettings, OutboxWorker

# Fixed name so `python -m app.worker` (where __name__ == "__main__") matches logging.md.
logger = logging.getLogger("app.worker")

WORKER_POOL_SIZE = 3
SHUTDOWN_TIMEOUT_SECONDS = 15


class SenderNotConfiguredError(RuntimeError):
    """Production needs a real sender (the SMTP sender, #145); the console one delivers nothing."""


def build_sender(config: AppConfig) -> EmailSender:
    """The sender the worker uses. Only the console sender exists until #145 adds SMTP.

    #145 replaces the body: return its SMTP sender built from the ``SMTP_*`` settings.
    """
    if config.APP_ENV == "production":
        raise SenderNotConfiguredError(
            "No SMTP sender is available yet (#145); refusing to mark emails SENT in production."
        )
    logger.warning("worker.console_sender", extra={"detail": "emails are logged, not delivered"})
    return ConsoleEmailSender()


def install_signal_handlers(stop_event: asyncio.Event) -> None:
    """Set ``stop_event`` on SIGTERM / SIGINT (``signal.signal`` fallback where unsupported)."""
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(signum, stop_event.set)
        except NotImplementedError:  # Windows event loop
            signal.signal(signum, lambda _n, _f: loop.call_soon_threadsafe(stop_event.set))


async def run_worker(
    engine: AsyncEngine, sender: EmailSender, config: AppConfig, stop_event: asyncio.Event
) -> None:
    """Run the loops until ``stop_event`` is set; the email in flight finishes first."""
    session_factory = create_session_factory(engine)
    outbox = OutboxWorker(
        session_factory, sender, OutboxSettings.from_config(config), stop_event=stop_event
    )
    async with asyncio.TaskGroup() as group:
        group.create_task(outbox.run())
        # The daily-job scheduler loop (#78) joins this TaskGroup.


async def _main() -> None:
    config = get_config()
    configure_logging(config.LOG_LEVEL)
    sender = build_sender(config)
    engine = create_engine(
        config.DATABASE_URL.get_secret_value(), pool_size=WORKER_POOL_SIZE, max_overflow=0
    )
    stop_event = asyncio.Event()
    install_signal_handlers(stop_event)
    logger.info("worker started")
    try:
        await run_worker(engine, sender, config, stop_event)
    finally:
        await asyncio.wait_for(engine.dispose(), timeout=SHUTDOWN_TIMEOUT_SECONDS)
    logger.info("worker stopped")


def main() -> None:
    """Entry point: run the worker until SIGTERM or SIGINT."""
    asyncio.run(_main())
