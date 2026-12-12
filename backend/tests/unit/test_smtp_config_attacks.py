"""SMTP settings (#145): which SMTP_SECURITY / SMTP_PORT / credential combinations start."""

import pytest
from pydantic import SecretStr, ValidationError

from tests.conftest import make_prod_config, make_test_config

CREDENTIALS = {"SMTP_USERNAME": "sender@example.test", "SMTP_PASSWORD": SecretStr("app-pass")}


@pytest.mark.parametrize(
    ("security", "port"),
    [
        # Port 465 is implicit TLS: a plain or STARTTLS client waits for a greeting that never
        # comes, so every email times out and uses up its attempts with no clear error.
        ("starttls", 465),
        ("none", 465),
        # Ports 587 and 25 greet in plain text: an implicit-TLS handshake fails on every email.
        ("ssl", 587),
        ("ssl", 25),
    ],
)
def test_a_security_mode_that_cannot_work_on_its_well_known_port_is_refused(
    security: str, port: int
) -> None:
    with pytest.raises(ValidationError) as caught:
        make_test_config(SMTP_SECURITY=security, SMTP_PORT=port)
    message = str(caught.value)
    assert "SMTP_SECURITY" in message
    assert "SMTP_PORT" in message


@pytest.mark.parametrize(
    ("security", "port", "with_credentials"),
    [
        ("none", 1025, False),  # Mailpit, the development default
        ("starttls", 587, True),  # Gmail
        ("ssl", 465, True),  # Gmail, implicit TLS
        ("starttls", 25, False),  # a relay that trusts the server's address
        ("starttls", 1025, False),  # Mailpit with TLS turned on
        ("ssl", 2465, True),  # a non-standard implicit-TLS port is the operator's call
    ],
)
def test_working_combinations_start(security: str, port: int, with_credentials: bool) -> None:
    credentials = CREDENTIALS if with_credentials else {}
    config = make_test_config(SMTP_SECURITY=security, SMTP_PORT=port, **credentials)
    # (ruff reads the upper-case settings as constants, hence this order)
    assert (security, port) == (config.SMTP_SECURITY, config.SMTP_PORT)


@pytest.mark.parametrize("port", [1025, 587, 465])
def test_credentials_without_tls_are_refused_on_any_port(port: int) -> None:
    with pytest.raises(ValidationError, match="SMTP_SECURITY"):
        make_test_config(SMTP_SECURITY="none", SMTP_PORT=port, **CREDENTIALS)


def test_production_needs_tls_and_accepts_the_gmail_settings() -> None:
    with pytest.raises(ValidationError, match="SMTP_SECURITY"):
        make_prod_config(SMTP_SECURITY="none", SMTP_PORT=1025)
    config = make_prod_config(
        SMTP_HOST="smtp.gmail.com", SMTP_SECURITY="starttls", SMTP_PORT=587, **CREDENTIALS
    )
    assert config.SMTP_USERNAME == "sender@example.test"


def test_refusals_name_the_variables_never_their_values() -> None:
    with pytest.raises(ValidationError) as caught:
        make_test_config(SMTP_SECURITY="none", SMTP_PORT=465, **CREDENTIALS)
    message = str(caught.value)
    assert "app-pass" not in message
    assert "sender@example.test" not in message
