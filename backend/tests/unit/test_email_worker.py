"""Unit tests for the outbox worker's pure logic and the renderer / sender contracts (#74)."""

import random
from collections.abc import Mapping

import pytest
from pydantic import SecretStr

from app.models.enums import EmailTemplate
from app.repositories.email_outbox import SentCounts
from app.services.email import render as render_module
from app.services.email.render import (
    EmailRenderError,
    RenderedEmail,
    UnknownTemplateError,
    register_renderer,
    render,
)
from app.services.email.sender import (
    PermanentEmailError,
    QuotaExceededError,
    SmtpAuthError,
    TemporaryEmailError,
    classify_smtp_reply,
)
from app.worker.outbox import (
    LAST_ERROR_MAX_CHARS,
    OutboxSettings,
    backoff_seconds,
    format_last_error,
    send_budget,
)
from app.worker.runner import SenderNotConfiguredError, build_sender
from tests.conftest import make_prod_config, make_test_config

# --- backoff --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("attempts", "expected"),
    [(1, 30), (2, 60), (3, 120), (4, 240), (5, 480), (6, 960), (7, 1920), (8, 3600), (50, 3600)],
)
def test_backoff_doubles_up_to_the_cap_with_twenty_percent_jitter(
    attempts: int, expected: float
) -> None:
    rng = random.Random(1)  # noqa: S311
    for _ in range(200):
        delay = backoff_seconds(attempts, base=30, maximum=3600, rng=rng)
        assert expected * 0.8 <= delay <= expected * 1.2


def test_backoff_jitter_actually_varies() -> None:
    delays = {round(backoff_seconds(3, base=30, maximum=3600), 3) for _ in range(20)}
    assert len(delays) > 1


# --- budget ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("minute", "day", "expected"),
    [(0, 0, 10), (18, 0, 2), (20, 0, 0), (25, 0, 0), (0, 395, 5), (0, 400, 0), (3, 399, 1)],
)
def test_send_budget_is_the_smallest_of_batch_minute_and_day(
    minute: int, day: int, expected: int
) -> None:
    settings = OutboxSettings(batch_size=10, max_per_minute=20, daily_limit=400)
    assert send_budget(settings, SentCounts(last_minute=minute, last_24h=day)) == expected


# --- last_error -----------------------------------------------------------------------------


def test_last_error_has_class_code_and_message() -> None:
    error = TemporaryEmailError("mailbox busy", smtp_code=451)
    assert format_last_error(error) == "TemporaryEmailError smtp_code=451: mailbox busy"


def test_last_error_without_a_code() -> None:
    assert format_last_error(TemporaryEmailError("timed out")) == "TemporaryEmailError: timed out"


def test_last_error_is_cut_to_1000_characters_of_message() -> None:
    text = format_last_error(PermanentEmailError("x" * 5000, smtp_code=550))
    assert text == "PermanentEmailError smtp_code=550: " + "x" * LAST_ERROR_MAX_CHARS


def test_last_error_removes_the_smtp_password_even_across_the_cut() -> None:
    password = "hunter2-app-password"  # noqa: S105
    message = "y" * (LAST_ERROR_MAX_CHARS - 5) + password
    text = format_last_error(SmtpAuthError(message, smtp_code=535), redact=(password,))
    assert password not in text
    assert "hunter2" not in text
    assert text.endswith("[REDA")  # the redaction marker itself is what the limit cuts


def test_last_error_of_an_unexpected_exception_is_only_its_class() -> None:
    assert format_last_error(ValueError("Aarav Patel aarav@ahduni.edu.in")) == "ValueError"


# --- classify_smtp_reply --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "text", "expected"),
    [
        (535, "5.7.8 Username and Password not accepted", SmtpAuthError),
        (550, "5.4.5 Daily user sending quota exceeded", QuotaExceededError),
        (421, "4.7.0 Try again later, rate limit", QuotaExceededError),
        (454, "4.7.0 Throttling failure", QuotaExceededError),
        (451, "4.3.0 Temporary problem", TemporaryEmailError),
        (550, "5.1.1 No such user", PermanentEmailError),
        (554, "5.7.1 Rejected", PermanentEmailError),
    ],
)
def test_classify_smtp_reply(code: int, text: str, expected: type[Exception]) -> None:
    error = classify_smtp_reply(code, text)
    assert type(error) is expected
    assert error.smtp_code == code


# --- renderer registry ----------------------------------------------------------------------


def test_unknown_template_is_a_render_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(render_module, "_RENDERERS", {})
    with pytest.raises(UnknownTemplateError) as caught:
        render(EmailTemplate.VERIFICATION_APPROVED, {})
    assert isinstance(caught.value, EmailRenderError)


def test_registered_renderer_is_used_and_cannot_be_registered_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(render_module, "_RENDERERS", {})

    @register_renderer(EmailTemplate.VERIFICATION_EXPIRING)
    def _expiring(payload: Mapping[str, object]) -> RenderedEmail:
        return RenderedEmail(subject="Expiring", text=str(payload["first_name"]))

    assert render(EmailTemplate.VERIFICATION_EXPIRING, {"first_name": "Aarav"}).text == "Aarav"
    with pytest.raises(ValueError, match="already registered"):
        register_renderer(EmailTemplate.VERIFICATION_EXPIRING)(_expiring)


# --- settings and sender --------------------------------------------------------------------


def test_settings_from_config_carry_the_smtp_password_for_redaction() -> None:
    config = make_test_config(SMTP_USER="u", SMTP_PASSWORD=SecretStr("s3cret-pass"))
    settings = OutboxSettings.from_config(config)
    assert settings.redact == ("s3cret-pass",)
    assert "s3cret-pass" not in repr(settings)
    assert settings.daily_limit == 400
    assert settings.batch_size == 10


def test_build_sender_refuses_production_until_smtp_exists() -> None:
    with pytest.raises(SenderNotConfiguredError):
        build_sender(make_prod_config())


def test_build_sender_returns_the_console_sender_in_development() -> None:
    assert type(build_sender(make_test_config())).__name__ == "ConsoleEmailSender"


def test_backoff_max_below_base_is_rejected() -> None:
    with pytest.raises(ValueError, match="EMAIL_BACKOFF_MAX_SECONDS"):
        make_test_config(EMAIL_BACKOFF_BASE_SECONDS=60, EMAIL_BACKOFF_MAX_SECONDS=30)


def test_email_defaults() -> None:
    config = make_test_config()
    assert (config.EMAIL_POLL_INTERVAL_SECONDS, config.EMAIL_BATCH_SIZE) == (5, 10)
    assert (config.EMAIL_BACKOFF_BASE_SECONDS, config.EMAIL_BACKOFF_MAX_SECONDS) == (30, 3600)
    assert config.EMAIL_QUOTA_PAUSE_SECONDS == 3600
    assert config.EMAIL_DAILY_LIMIT == 400
