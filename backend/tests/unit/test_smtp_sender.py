"""``SmtpEmailSender`` against an in-process SMTP server (#145)."""

import logging
import socket

import pytest

from app.services.email.render import InlineImage, RenderedEmail
from app.services.email.sender import (
    PermanentEmailError,
    QuotaExceededError,
    SmtpAuthError,
    TemporaryEmailError,
)
from app.services.email.smtp import AUTH_FAILED_MESSAGE, SmtpEmailSender, SmtpSettings
from tests.fake_smtp import GOOD_PASSWORD, GOOD_USERNAME, FakeSmtpServer, smtp_server  # noqa: F401

pytestmark = pytest.mark.filterwarnings("ignore:Requiring AUTH:UserWarning")

MESSAGE = RenderedEmail(subject="Your ID was approved", text="Plain body")


def _sender(server: FakeSmtpServer, **overrides: object) -> SmtpEmailSender:
    values: dict[str, object] = {
        "host": "127.0.0.1",
        "port": server.port,
        "security": "none",
        "from_address": "AU Sports Booking <sender@example.test>",
        "username": GOOD_USERNAME,
        "password": GOOD_PASSWORD,
        "timeout": 5,
    }
    values.update(overrides)
    return SmtpEmailSender(SmtpSettings(**values))  # type: ignore[arg-type]


async def test_a_message_is_delivered_with_its_headers_and_body(
    smtp_server: FakeSmtpServer,  # noqa: F811
) -> None:
    await _sender(smtp_server, reply_to="office@example.test").send("student@example.test", MESSAGE)

    (received,) = smtp_server.messages
    assert received["To"] == "student@example.test"
    assert received["From"] == "AU Sports Booking <sender@example.test>"
    assert received["Reply-To"] == "office@example.test"
    assert received["Subject"] == "Your ID was approved"
    assert received.get_content().strip() == "Plain body"
    assert smtp_server.logins == [(GOOD_USERNAME, GOOD_PASSWORD)]


async def test_html_and_inline_images_are_attached(smtp_server: FakeSmtpServer) -> None:  # noqa: F811
    rendered = RenderedEmail(
        subject="Hi",
        text="text",
        html='<p>hi</p><img src="cid:logo">',
        inline_images=(InlineImage("logo", "image/png", b"\x89PNG-bytes"),),
    )

    await _sender(smtp_server).send("student@example.test", rendered)

    (received,) = smtp_server.messages
    types = {part.get_content_type() for part in received.walk()}
    assert {"text/plain", "text/html", "image/png"} <= types


async def test_no_login_is_attempted_without_credentials() -> None:
    server = FakeSmtpServer(require_auth=False)
    server.start()
    try:
        await _sender(server, username=None, password=None).send("a@example.test", MESSAGE)
    finally:
        server.stop()
    assert server.logins == []
    assert len(server.messages) == 1


async def test_wrong_password_is_an_auth_error_that_never_shows_the_password(
    smtp_server: FakeSmtpServer,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    wrong = "wrong-app-password-9999"
    caplog.set_level(logging.DEBUG)

    with pytest.raises(SmtpAuthError) as caught:
        await _sender(smtp_server, password=wrong).send("student@example.test", MESSAGE)

    assert caught.value.smtp_code == 535
    assert str(caught.value) == AUTH_FAILED_MESSAGE
    secret_free = [str(caught.value), repr(caught.value), caplog.text]
    assert all(wrong not in text and GOOD_PASSWORD not in text for text in secret_free)
    assert smtp_server.messages == []


async def test_a_refused_recipient_is_permanent(smtp_server: FakeSmtpServer) -> None:  # noqa: F811
    smtp_server.rcpt_reply = "550 5.1.1 No such user"

    with pytest.raises(PermanentEmailError) as caught:
        await _sender(smtp_server).send("nobody@example.test", MESSAGE)

    assert caught.value.smtp_code == 550


async def test_a_4xx_reply_is_temporary(smtp_server: FakeSmtpServer) -> None:  # noqa: F811
    smtp_server.rcpt_reply = "451 4.3.0 Try again later"

    with pytest.raises(TemporaryEmailError) as caught:
        await _sender(smtp_server).send("student@example.test", MESSAGE)

    assert caught.value.smtp_code == 451


async def test_the_gmail_daily_quota_reply_is_a_quota_error(
    smtp_server: FakeSmtpServer,  # noqa: F811
) -> None:
    smtp_server.rcpt_reply = "550 5.4.5 Daily user sending limit exceeded"

    with pytest.raises(QuotaExceededError):
        await _sender(smtp_server).send("student@example.test", MESSAGE)


async def test_a_refused_connection_is_temporary(smtp_server: FakeSmtpServer) -> None:  # noqa: F811
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]  # nothing listens here once the socket is closed

    with pytest.raises(TemporaryEmailError):
        await _sender(smtp_server, port=closed_port).send("student@example.test", MESSAGE)


async def test_starttls_against_a_server_without_it_is_a_retryable_config_error(
    smtp_server: FakeSmtpServer,  # noqa: F811
) -> None:
    with pytest.raises(TemporaryEmailError, match="STARTTLS"):
        await _sender(smtp_server, security="starttls").send("student@example.test", MESSAGE)


def test_settings_repr_hides_the_password() -> None:
    settings = SmtpSettings(
        host="h",
        port=1,
        security="none",
        from_address="a@b.c",
        password="hunter2-secret",  # noqa: S106
    )
    assert "hunter2-secret" not in repr(settings)
