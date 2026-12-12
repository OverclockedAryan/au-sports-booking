"""Unit tests for the async database engine, session factory, and session dependency."""

from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import Request

from app.db.session import create_engine, create_session_factory, get_session


class _FakeAsyncSession:
    def __init__(self, *, active_tx: bool) -> None:
        self.active_tx = active_tx
        self.rollback_calls = 0
        self.closed = False

    async def __aenter__(self) -> "_FakeAsyncSession":
        return self

    async def __aexit__(self, *_args: object) -> None:
        self.closed = True

    def in_transaction(self) -> bool:
        return self.active_tx

    async def rollback(self) -> None:
        self.rollback_calls += 1
        self.active_tx = False


def _make_request(session_factory: object) -> Request:
    app = SimpleNamespace(state=SimpleNamespace(session_factory=session_factory))
    return cast(Request, SimpleNamespace(app=app))


async def test_create_engine_and_session_factory_defaults() -> None:
    engine = create_engine("postgresql+asyncpg://user:pass@localhost:5432/au_sports")
    try:
        assert engine.pool._pre_ping is True
        # Bound values never appear in database error text (logging.md).
        assert engine.sync_engine.hide_parameters is True
        factory = create_session_factory(engine)
        assert factory.kw["expire_on_commit"] is False
    finally:
        await engine.dispose()


async def test_get_session_raises_when_factory_not_initialized() -> None:
    gen = cast(AsyncGenerator[object], get_session(_make_request(None)))

    with pytest.raises(RuntimeError, match="Database session factory is not initialized"):
        await anext(gen)


async def test_get_session_rolls_back_uncommitted_transaction_on_exit() -> None:
    fake_session = _FakeAsyncSession(active_tx=True)
    gen = cast(AsyncGenerator[object], get_session(_make_request(lambda: fake_session)))

    yielded = await anext(gen)
    assert yielded is fake_session

    await gen.aclose()
    assert fake_session.rollback_calls == 1
    assert fake_session.closed


async def test_get_session_rolls_back_uncommitted_transaction_on_error() -> None:
    fake_session = _FakeAsyncSession(active_tx=True)
    gen = cast(AsyncGenerator[object], get_session(_make_request(lambda: fake_session)))

    await anext(gen)
    with pytest.raises(ValueError, match="boom"):
        await gen.athrow(ValueError("boom"))

    assert fake_session.rollback_calls == 1
    assert fake_session.closed


async def test_get_session_skips_rollback_when_no_active_transaction() -> None:
    fake_session = _FakeAsyncSession(active_tx=False)
    gen = cast(AsyncGenerator[object], get_session(_make_request(lambda: fake_session)))

    yielded = await anext(gen)
    assert yielded is fake_session

    await gen.aclose()
    assert fake_session.rollback_calls == 0
    assert fake_session.closed
