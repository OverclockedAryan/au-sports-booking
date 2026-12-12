"""The SMTP ``EmailSender`` (#145): Mailpit in development, a temporary team Gmail mailbox for now.

Everything comes from the ``SMTP_*`` settings. The blocking ``smtplib`` client runs in a worker
thread (one short connection per message, which is plenty at the daily limit). Failures become the
typed errors the outbox worker understands (``sender.py``). Error messages are written here and
never quote the server's text for a login failure, and never contain the password.
"""

import asyncio
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Literal

from app.core.config import AppConfig
from app.services.email.render import RenderedEmail
from app.services.email.sender import (
    PermanentEmailError,
    SmtpAuthError,
    TemporaryEmailError,
    classify_smtp_reply,
)

# Socket timeout of each SMTP operation. Not longer than the worker's bound on one send
# (SEND_TIMEOUT_SECONDS, 10 s): once the worker has given up and recorded a retry, a stalled
# connection must not linger (and maybe still deliver), and a stopping worker waits for it.
SMTP_TIMEOUT_SECONDS = 10
AUTH_FAILED_MESSAGE = (
    "SMTP login was rejected by the server; check SMTP_USERNAME and SMTP_PASSWORD "
    "(Gmail needs an App password, not the account password)."
)


@dataclass(frozen=True)
class SmtpSettings:
    """Connection settings. ``password`` is hidden from ``repr`` so it cannot reach a log."""

    host: str
    port: int
    security: Literal["starttls", "ssl", "none"]
    from_address: str
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    reply_to: str | None = None
    timeout: float = SMTP_TIMEOUT_SECONDS

    @classmethod
    def from_config(cls, config: AppConfig) -> "SmtpSettings":
        """Build the settings from the environment-backed ``AppConfig``."""
        password = config.SMTP_PASSWORD.get_secret_value() if config.SMTP_PASSWORD else None
        return cls(
            host=config.SMTP_HOST,
            port=config.SMTP_PORT,
            security=config.SMTP_SECURITY,
            from_address=config.SMTP_FROM,
            username=config.SMTP_USERNAME,
            password=password,
            reply_to=config.SMTP_REPLY_TO,
        )


def is_plain_address(address: str) -> bool:
    """Whether ``address`` is exactly one bare ``local@domain`` address.

    No display name, no list, no whitespace or control characters: the recipient of an outbox
    row (or of the test command) must never expand into other or additional recipients.
    """
    local, at, domain = address.partition("@")
    if not (local and at and domain) or "@" in domain:
        return False
    if any(ch.isspace() or not ch.isprintable() for ch in address):
        return False
    return parseaddr(address)[1] == address


def build_message(settings: SmtpSettings, to_email: str, rendered: RenderedEmail) -> EmailMessage:
    """Assemble the MIME message (``EmailMessage`` refuses header values with line breaks)."""
    message = EmailMessage()
    message["From"] = settings.from_address
    message["To"] = to_email
    message["Subject"] = rendered.subject
    if settings.reply_to:
        message["Reply-To"] = settings.reply_to
    message.set_content(rendered.text)
    if rendered.html is not None:
        message.add_alternative(rendered.html, subtype="html")
        html_part = message.get_body(preferencelist=("html",))
        if html_part is not None:
            for image in rendered.inline_images:
                maintype, _, subtype = image.content_type.partition("/")
                html_part.add_related(
                    image.data, maintype=maintype, subtype=subtype, cid=f"<{image.content_id}>"
                )
    return message


class SmtpEmailSender:
    """Delivers one message over SMTP, mapping failures to the worker's typed errors."""

    def __init__(self, settings: SmtpSettings) -> None:
        self._settings = settings

    async def send(self, to_email: str, message: RenderedEmail) -> None:
        """Send ``message`` to ``to_email`` or raise an ``EmailSendError`` subclass."""
        if not is_plain_address(to_email):
            # Retrying cannot fix the address; it is not quoted (personal data, last_error).
            raise PermanentEmailError("The recipient is not one plain email address.")
        try:
            mime = build_message(self._settings, to_email, message)
        except (ValueError, TypeError) as exc:
            # A header value with a line break (header injection) or a malformed part. The same
            # rendered email fails the same way every time, so it is permanent. The value itself
            # is not quoted: it may hold personal data and would end up in last_error.
            raise PermanentEmailError(
                f"The message could not be built ({type(exc).__name__}): a header value has a "
                "line break or a part is invalid."
            ) from None
        await asyncio.to_thread(self._send_blocking, mime, to_email)

    def _send_blocking(self, mime: EmailMessage, to_email: str) -> None:
        settings = self._settings
        try:
            with self._connect() as client:
                if settings.security == "starttls":
                    client.starttls(context=ssl.create_default_context())
                    client.ehlo()
                if settings.username is not None and settings.password is not None:
                    client.login(settings.username, settings.password)
                # The envelope recipient is given explicitly, never derived from the headers.
                client.send_message(mime, to_addrs=[to_email])
        except smtplib.SMTPAuthenticationError as exc:
            # The server's text is left out on purpose: only the code is kept.
            raise SmtpAuthError(AUTH_FAILED_MESSAGE, smtp_code=exc.smtp_code) from None
        except smtplib.SMTPRecipientsRefused as exc:
            code, text = next(iter(exc.recipients.values()), (550, b"recipient refused"))
            raise classify_smtp_reply(code, _decode(text)) from None
        except smtplib.SMTPResponseException as exc:
            raise classify_smtp_reply(exc.smtp_code, _decode(exc.smtp_error)) from None
        except smtplib.SMTPNotSupportedError:
            # A configuration problem: retried, so the email is not lost once it is fixed.
            raise TemporaryEmailError(
                "The SMTP server does not offer the extension this configuration needs "
                "(STARTTLS or AUTH); check SMTP_SECURITY and SMTP_PORT."
            ) from None
        except (smtplib.SMTPException, OSError) as exc:
            # Connection refused, reset, timeout, TLS trouble: worth retrying. Class name only.
            raise TemporaryEmailError(f"SMTP connection problem ({type(exc).__name__}).") from None

    def _connect(self) -> smtplib.SMTP:
        settings = self._settings
        if settings.security == "ssl":
            return smtplib.SMTP_SSL(
                settings.host,
                settings.port,
                timeout=settings.timeout,
                context=ssl.create_default_context(),
            )
        return smtplib.SMTP(settings.host, settings.port, timeout=settings.timeout)


def build_smtp_sender(config: AppConfig) -> SmtpEmailSender:
    """The SMTP sender for the current environment (Mailpit by default, Gmail when configured)."""
    return SmtpEmailSender(SmtpSettings.from_config(config))


def _decode(text: bytes | str) -> str:
    return text.decode("utf-8", "replace") if isinstance(text, bytes) else text
