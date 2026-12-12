"""An in-process SMTP server (aiosmtpd) for sender tests (#145): records mail, can refuse it."""

import ipaddress
import socket
import ssl
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default
from typing import Any

import pytest
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import SMTP, AuthResult, Envelope, LoginPassword, Session
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

GOOD_USERNAME = "sender@example.test"
GOOD_PASSWORD = "app-password-1234"  # noqa: S105


class _Handler:
    def __init__(self, server: "FakeSmtpServer") -> None:
        self._server = server

    async def handle_MAIL(
        self, smtp: SMTP, session: Session, envelope: Envelope, address: str, mail_options: Any
    ) -> str:
        if self._server.mail_reply is not None:
            return self._server.mail_reply
        envelope.mail_from = address
        envelope.mail_options.extend(mail_options)
        return "250 OK"

    async def handle_RCPT(
        self, smtp: SMTP, session: Session, envelope: Envelope, address: str, rcpt_options: Any
    ) -> str:
        if self._server.rcpt_reply is not None:
            return self._server.rcpt_reply
        envelope.rcpt_tos.append(address)
        return "250 OK"

    async def handle_DATA(self, smtp: SMTP, session: Session, envelope: Envelope) -> str:
        if self._server.data_reply is not None:
            return self._server.data_reply
        parsed = BytesParser(policy=default).parsebytes(bytes(envelope.original_content or b""))
        self._server.messages.append(parsed)
        self._server.envelopes.append((str(envelope.mail_from), list(envelope.rcpt_tos)))
        self._server.tls_used.append(session.ssl is not None)
        return "250 Message accepted"


class FakeSmtpServer:
    """Runs on a free local port; ``messages`` holds what it accepted.

    ``envelopes`` holds each accepted message's ``(MAIL FROM, [RCPT TO...])`` and ``tls_used``
    whether its session was encrypted. Set ``mail_reply`` / ``rcpt_reply`` / ``data_reply`` to
    answer that command with a reply instead, and ``auth_failure_reply`` to change the reply to a
    failed login (aiosmtpd's default is ``535 5.7.8``). ``tls_context`` offers STARTTLS (and then
    allows a login only after it); ``ssl_context`` makes the whole connection TLS (port 465 style).
    """

    def __init__(
        self,
        *,
        require_auth: bool = True,
        tls_context: ssl.SSLContext | None = None,
        ssl_context: ssl.SSLContext | None = None,
        data_size_limit: int | None = None,
    ) -> None:
        self.messages: list[EmailMessage] = []
        self.envelopes: list[tuple[str, list[str]]] = []
        self.tls_used: list[bool] = []
        self.mail_reply: str | None = None
        self.rcpt_reply: str | None = None
        self.data_reply: str | None = None
        self.auth_failure_reply: str | None = None
        self.logins: list[tuple[str, str]] = []
        options: dict[str, Any] = {"auth_require_tls": tls_context is not None}
        if tls_context is not None:
            options["tls_context"] = tls_context
        if data_size_limit is not None:
            options["data_size_limit"] = data_size_limit
        self._controller = Controller(
            _Handler(self),
            hostname="127.0.0.1",
            port=_free_port(),
            ssl_context=ssl_context,
            authenticator=self._authenticate,
            auth_required=require_auth,
            auth_exclude_mechanism=["LOGIN"],  # one mechanism, so one 535 like Gmail replies
            **options,
        )

    def _authenticate(
        self, server: SMTP, session: Session, envelope: Envelope, mechanism: str, data: Any
    ) -> AuthResult:
        if not isinstance(data, LoginPassword):
            return AuthResult(success=False, handled=False)
        username, password = data.login.decode(), data.password.decode()
        self.logins.append((username, password))
        ok = (username, password) == (GOOD_USERNAME, GOOD_PASSWORD)
        if ok:
            return AuthResult(success=True)
        return AuthResult(success=False, handled=False, message=self.auth_failure_reply)

    @property
    def port(self) -> int:
        return int(self._controller.port)

    def start(self) -> None:
        self._controller.start()

    def stop(self) -> None:
        self._controller.stop()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def smtp_server() -> Iterator[FakeSmtpServer]:
    server = FakeSmtpServer()
    server.start()
    yield server
    server.stop()


# --- TLS: a throwaway CA and a certificate for 127.0.0.1 -------------------------------------

_VALID_FROM = datetime(2000, 1, 1, tzinfo=UTC)
_VALID_TO = datetime(2100, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class TlsFiles:
    """``ca_file`` is what a client must trust; ``server_context`` serves the certificate."""

    ca_file: str
    server_context: ssl.SSLContext


def make_test_tls(directory: str) -> TlsFiles:
    """Write a CA and a server certificate (127.0.0.1, localhost) that pass strict verification."""
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AU Sports test CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_VALID_FROM)
        .not_valid_after(_VALID_TO)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(_key_usage(cert_sign=True), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    names = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_VALID_FROM)
        .not_valid_after(_VALID_TO)
        .add_extension(x509.SubjectAlternativeName(names), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_key_usage(cert_sign=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_file = f"{directory}/ca.pem"
    cert_file = f"{directory}/server.pem"
    key_file = f"{directory}/server.key"
    with open(ca_file, "wb") as out:
        out.write(ca_cert.public_bytes(serialization.Encoding.PEM))
    with open(cert_file, "wb") as out:
        out.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_file, "wb") as out:
        out.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    return TlsFiles(ca_file=ca_file, server_context=context)


def _key_usage(*, cert_sign: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=True,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=cert_sign,
        crl_sign=cert_sign,
        encipher_only=False,
        decipher_only=False,
    )
