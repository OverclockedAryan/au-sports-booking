"""Attacks on ``SmtpEmailSender`` (#145) against an in-process SMTP server (aiosmtpd): header and
recipient injection, hostile replies, TLS downgrades, huge bodies, and secrets."""

import io
import logging
import socket
import time
from pathlib import Path

import pytest

from app.cli import EXIT_OK, EXIT_REFUSED, EXIT_SEND_FAILED, main
from app.core.logging import JsonFormatter, RedactionFilter
from app.services.email.render import RenderedEmail
from app.services.email.sender import (
    PermanentEmailError,
    QuotaExceededError,
    SmtpAuthError,
    TemporaryEmailError,
)
from app.services.email.smtp import SMTP_TIMEOUT_SECONDS, SmtpEmailSender, SmtpSettings
from app.worker.outbox import SEND_TIMEOUT_SECONDS
from app.worker.runner import build_sender
from tests.conftest import make_test_config
from tests.fake_smtp import (
    GOOD_PASSWORD,
    GOOD_USERNAME,
    FakeSmtpServer,
    TlsFiles,
    make_test_tls,
    smtp_server,  # noqa: F401
)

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


# --- header injection through the subject ----------------------------------------------------


@pytest.mark.parametrize(
    "subject",
    [
        "Approved\r\nBcc: attacker@evil.test",
        "Approved\nBcc: attacker@evil.test",
        "Approved\rX-Injected: 1",
        "Approved\u2028Bcc: attacker@evil.test",  # Unicode line separator
        "Approved\x0bBcc: attacker@evil.test",  # vertical tab: also a line break to the parser
    ],
)
async def test_a_subject_with_a_line_break_is_a_permanent_failure_and_sends_nothing(
    smtp_server: FakeSmtpServer,  # noqa: F811
    subject: str,
) -> None:
    # Retrying cannot fix the rendered subject, so it must not burn EMAIL_MAX_ATTEMPTS retries
    # (an unexpected exception counts as temporary), and no injected header may go out.
    with pytest.raises(PermanentEmailError) as caught:
        await _sender(smtp_server).send("student@example.test", RenderedEmail(subject, "body"))

    assert "attacker" not in str(caught.value)  # the value is not echoed into last_error
    assert smtp_server.messages == []
    assert smtp_server.logins == []  # refused before connecting


# --- recipient injection ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "to_email",
    [
        "victim@example.test, attacker@evil.test",  # a list: both would get the email
        "victim@example.test,attacker@evil.test",
        "Victim <attacker@evil.test>",  # a display name hiding another address
        "victim@example.test\r\nBcc: attacker@evil.test",
        "victim@example.test attacker@evil.test",
        "victim@example.test\x00attacker@evil.test",
        "victim@example.test\u2028",
        "",
        "no-at-sign",
        "two@at@signs.test",
        "@example.test",
        "victim@",
    ],
)
async def test_anything_but_one_plain_recipient_is_refused_before_connecting(
    smtp_server: FakeSmtpServer,  # noqa: F811
    to_email: str,
) -> None:
    with pytest.raises(PermanentEmailError) as caught:
        await _sender(smtp_server).send(to_email, MESSAGE)

    assert "attacker" not in str(caught.value)
    assert smtp_server.envelopes == []
    assert smtp_server.logins == []


async def test_the_envelope_goes_to_exactly_the_row_recipient(
    smtp_server: FakeSmtpServer,  # noqa: F811
) -> None:
    await _sender(smtp_server).send("student@example.test", MESSAGE)

    assert smtp_server.envelopes == [("sender@example.test", ["student@example.test"])]


# --- timeouts --------------------------------------------------------------------------------


def test_a_stalled_smtp_operation_gives_up_within_the_workers_send_bound() -> None:
    # The worker stops waiting after SEND_TIMEOUT_SECONDS and records a retry, but the blocking
    # smtplib thread keeps its connection until its own socket timeout: a longer timeout could
    # still deliver the email after the retry was scheduled, and a stopping worker waits for
    # that thread before the process exits.
    assert SMTP_TIMEOUT_SECONDS <= SEND_TIMEOUT_SECONDS
    settings = SmtpSettings(host="h", port=1, security="none", from_address="a@example.test")
    assert settings.timeout == SMTP_TIMEOUT_SECONDS


async def test_a_server_that_accepts_but_never_greets_is_a_quick_temporary_failure() -> None:
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen(1)  # the kernel completes the handshake; nobody ever answers
        settings = SmtpSettings(
            host="127.0.0.1",
            port=silent.getsockname()[1],
            security="none",
            from_address="a@example.test",
            timeout=0.5,
        )
        started = time.monotonic()
        with pytest.raises(TemporaryEmailError, match="connection problem"):
            await SmtpEmailSender(settings).send("student@example.test", MESSAGE)
    assert time.monotonic() - started < 5


# --- TLS: no downgrade, no untrusted server, no password in clear ----------------------------


@pytest.fixture
def tls(tmp_path: Path) -> TlsFiles:
    return make_test_tls(str(tmp_path))


def _started(server: FakeSmtpServer) -> FakeSmtpServer:
    server.start()
    return server


async def test_starttls_logs_in_and_delivers_only_over_tls(
    tls: TlsFiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", tls.ca_file)  # the sender's default context trusts it
    server = _started(FakeSmtpServer(tls_context=tls.server_context))
    try:
        await _sender(server, security="starttls").send("student@example.test", MESSAGE)
    finally:
        server.stop()
    assert server.logins == [(GOOD_USERNAME, GOOD_PASSWORD)]
    assert server.tls_used == [True]


async def test_implicit_tls_logs_in_and_delivers(
    tls: TlsFiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", tls.ca_file)
    server = _started(FakeSmtpServer(ssl_context=tls.server_context))
    try:
        await _sender(server, security="ssl").send("student@example.test", MESSAGE)
    finally:
        server.stop()
    assert server.logins == [(GOOD_USERNAME, GOOD_PASSWORD)]
    assert len(server.messages) == 1


@pytest.mark.parametrize("security", ["starttls", "ssl"])
async def test_an_untrusted_certificate_is_refused_before_the_password_is_sent(
    tls: TlsFiles, security: str
) -> None:
    # No SSL_CERT_FILE: the throwaway CA is not trusted, like a man in the middle's would not be.
    tls_option = "tls_context" if security == "starttls" else "ssl_context"
    server = _started(FakeSmtpServer(**{tls_option: tls.server_context}))  # type: ignore[arg-type]
    try:
        with pytest.raises(TemporaryEmailError, match="SSLCertVerificationError"):
            await _sender(server, security=security).send("student@example.test", MESSAGE)
    finally:
        server.stop()
    assert server.logins == []
    assert server.messages == []


async def test_starttls_stripped_by_the_server_never_sends_the_password_in_clear(
    smtp_server: FakeSmtpServer,  # noqa: F811
) -> None:
    # The fake offers no STARTTLS (as if a man in the middle removed it from EHLO).
    with pytest.raises(TemporaryEmailError, match="STARTTLS"):
        await _sender(smtp_server, security="starttls").send("student@example.test", MESSAGE)
    assert smtp_server.logins == []
    assert smtp_server.messages == []


# --- replies at every stage ------------------------------------------------------------------


async def test_a_login_the_server_refuses_with_534_is_an_auth_error_without_its_text(
    smtp_server: FakeSmtpServer,  # noqa: F811
) -> None:
    smtp_server.auth_failure_reply = "534 5.7.9 Application-specific password required."

    account_password = "the-account-password"  # noqa: S105
    with pytest.raises(SmtpAuthError) as caught:
        await _sender(smtp_server, password=account_password).send("student@example.test", MESSAGE)

    assert caught.value.smtp_code == 534
    assert "Application-specific" not in str(caught.value)
    assert "the-account-password" not in repr(caught.value)


async def test_a_server_that_needs_a_login_we_do_not_have_is_an_auth_error() -> None:
    # SMTP_USERNAME / SMTP_PASSWORD left empty against a server that requires a login: 530.
    server = _started(FakeSmtpServer(require_auth=True))
    try:
        with pytest.raises(SmtpAuthError) as caught:
            await _sender(server, username=None, password=None).send("a@example.test", MESSAGE)
    finally:
        server.stop()
    assert caught.value.smtp_code == 530


@pytest.mark.parametrize(
    ("stage", "reply", "expected"),
    [
        ("mail_reply", "550 5.4.5 Daily user sending limit exceeded.", QuotaExceededError),
        ("data_reply", "550 5.4.5 Daily user sending limit exceeded.", QuotaExceededError),
        ("data_reply", "421 4.7.0 Try again later, closing connection.", QuotaExceededError),
        ("rcpt_reply", "452 4.2.2 The recipient's inbox is out of storage", TemporaryEmailError),
        ("data_reply", "451 4.3.0 Mail server temporarily rejected message", TemporaryEmailError),
        ("mail_reply", "553 5.1.8 Sender address rejected", PermanentEmailError),
        ("data_reply", "554 5.7.1 Message rejected as spam", PermanentEmailError),
        # A permanent rejection that only echoes "5.4.5" in the address is not a quota reply.
        ("rcpt_reply", "550 5.1.1 <ravi.5.4.5@example.test>: unknown user", PermanentEmailError),
    ],
)
async def test_replies_at_every_stage_map_to_the_right_error(
    smtp_server: FakeSmtpServer,  # noqa: F811
    stage: str,
    reply: str,
    expected: type[Exception],
) -> None:
    setattr(smtp_server, stage, reply)

    with pytest.raises(expected) as caught:
        await _sender(smtp_server).send("student@example.test", MESSAGE)

    assert type(caught.value) is expected
    assert smtp_server.messages == []


# --- bodies ----------------------------------------------------------------------------------


async def test_a_large_body_with_long_lines_arrives_intact(
    smtp_server: FakeSmtpServer,  # noqa: F811
) -> None:
    body = ("x" * 5000 + "\n") * 600  # ~3 MB, lines far over SMTP's 998-character limit
    html = "<p>" + "y" * 100_000 + "</p>"

    await _sender(smtp_server).send("student@example.test", RenderedEmail("Big", body, html))

    (received,) = smtp_server.messages
    parts = {
        p.get_content_type(): _text(p.get_content())
        for p in received.walk()
        if not p.is_multipart()
    }
    same_text, same_html = parts["text/plain"] == body, parts["text/html"].rstrip() == html
    assert same_text  # compared as booleans: a pytest diff of megabytes would never finish
    assert same_html


async def test_a_body_over_the_servers_size_limit_is_permanent() -> None:
    server = _started(FakeSmtpServer(data_size_limit=50_000))
    try:
        with pytest.raises(PermanentEmailError) as caught:
            await _sender(server).send("student@example.test", RenderedEmail("Big", "z" * 200_000))
    finally:
        server.stop()
    assert caught.value.smtp_code == 552
    assert server.messages == []


async def test_unicode_subject_and_body_arrive_unchanged(
    smtp_server: FakeSmtpServer,  # noqa: F811
) -> None:
    badminton = "\u092c\u0948\u0921\u092e\u093f\u0902\u091f\u0928"  # in Devanagari
    subject = f"Booking cancelled \u2013 Court 2 ({badminton}) \U0001f3f8"
    body = "Namaste \u0906\u0930\u0935, your 07:00\u201307:50 slot was cancelled.\n"

    await _sender(smtp_server).send("student@example.test", RenderedEmail(subject, body))

    (received,) = smtp_server.messages
    assert received["Subject"] == subject
    assert _text(received.get_content()) == body


def _text(content: object) -> str:
    """A received text part with the wire's CRLF line ends turned back into newlines."""
    return str(content).replace("\r\n", "\n")


# --- the test-email command, end to end ------------------------------------------------------


def _cli_config(server: FakeSmtpServer, **overrides: object) -> object:
    values: dict[str, object] = {"SMTP_HOST": "127.0.0.1", "SMTP_PORT": server.port}
    values.update(overrides)
    return make_test_config(**values)


def test_send_test_email_delivers_through_the_configured_server(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    server = _started(FakeSmtpServer(require_auth=False))
    monkeypatch.setattr("app.cli.get_config", lambda: _cli_config(server))
    try:
        code = main(["send-test-email", "me@example.test"])
    finally:
        server.stop()
    assert code == EXIT_OK
    assert server.envelopes == [("sports-noreply@ahduni.edu.in", ["me@example.test"])]
    assert "me@example.test" in capsys.readouterr().out


def test_send_test_email_with_a_wrong_password_never_prints_it(
    tls: TlsFiles, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from pydantic import SecretStr

    monkeypatch.setenv("SSL_CERT_FILE", tls.ca_file)
    server = _started(FakeSmtpServer(tls_context=tls.server_context))
    config = _cli_config(
        server,
        SMTP_SECURITY="starttls",
        SMTP_USERNAME=GOOD_USERNAME,
        SMTP_PASSWORD=SecretStr("wrong-pass-77"),
    )
    monkeypatch.setattr("app.cli.get_config", lambda: config)
    try:
        code = main(["send-test-email", "me@example.test"])
    finally:
        server.stop()
    out, err = capsys.readouterr()
    assert code == EXIT_SEND_FAILED
    assert "SmtpAuthError (SMTP 535)" in err
    assert "wrong-pass-77" not in out + err
    assert GOOD_USERNAME not in out + err
    assert server.messages == []


@pytest.mark.parametrize(
    "address", ["me@example.test\r\nBcc: x@evil.test", "me@example.test\x00", "a@b, c@d"]
)
def test_send_test_email_refuses_an_injected_address_without_connecting(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    server = _started(FakeSmtpServer(require_auth=False))
    monkeypatch.setattr("app.cli.get_config", lambda: _cli_config(server))
    try:
        code = main(["send-test-email", address])
    finally:
        server.stop()
    assert code == EXIT_REFUSED
    assert server.envelopes == []


# --- secrets in logs -------------------------------------------------------------------------


def test_the_worker_start_up_line_names_the_server_never_the_account_or_password() -> None:
    from pydantic import SecretStr

    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.addFilter(RedactionFilter())
    logger = logging.getLogger("app.worker")
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        build_sender(
            make_test_config(
                SMTP_HOST="smtp.gmail.com",
                SMTP_PORT=587,
                SMTP_SECURITY="starttls",
                SMTP_USERNAME="team.mailbox@example.test",
                SMTP_PASSWORD=SecretStr("abcd efgh ijkl mnop"),
            )
        )
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
    output = stream.getvalue()
    assert '"smtp_host": "smtp.gmail.com"' in output
    assert '"smtp_auth": true' in output
    assert "team.mailbox" not in output
    assert "abcd efgh" not in output
