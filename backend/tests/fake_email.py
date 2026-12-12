"""Test doubles for the email outbox worker (#74): a scripted sender, a clock and renderers."""

import asyncio
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest

from app.models.enums import EmailTemplate
from app.services.email import render as render_module
from app.services.email.render import RenderedEmail
from app.worker.outbox import OutboxSettings


class FakeEmailSender:
    """Records every send; ``errors`` is consumed one entry per call (``None`` means success)."""

    def __init__(self, errors: list[Exception | None] | None = None, *, delay: float = 0) -> None:
        self.sent: list[tuple[str, RenderedEmail]] = []
        self.errors = list(errors or [])
        self.delay = delay
        self.started = asyncio.Event()
        self.gate: asyncio.Event | None = None

    @property
    def recipients(self) -> list[str]:
        return [to_email for to_email, _ in self.sent]

    async def send(self, to_email: str, message: RenderedEmail) -> None:
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.errors:
            error = self.errors.pop(0)
            if error is not None:
                raise error
        self.sent.append((to_email, message))


class FakeClock:
    """A settable clock for the worker's ``clock`` argument."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: Any) -> None:
        self.now += timedelta(**delta)


def make_settings(**overrides: Any) -> OutboxSettings:
    """Settings with generous limits; override what a test is about."""
    values: dict[str, Any] = {
        "poll_interval_seconds": 5,
        "batch_size": 100,
        "max_per_minute": 1000,
        "daily_limit": 10000,
        "max_attempts": 8,
        "backoff_base_seconds": 30,
        "backoff_max_seconds": 3600,
        "quota_pause_seconds": 3600,
    }
    values.update(overrides)
    return OutboxSettings(**values)


@pytest.fixture
def stub_renderers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Register a trivial renderer for every template (the real ones come with #76 / #77)."""

    def _stub(template: EmailTemplate) -> Any:
        return lambda payload: RenderedEmail(subject=template.value, text="body")

    monkeypatch.setattr(render_module, "_RENDERERS", {t: _stub(t) for t in EmailTemplate})
    yield
