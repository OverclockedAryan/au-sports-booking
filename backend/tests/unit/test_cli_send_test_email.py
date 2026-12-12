"""``python -m app.cli send-test-email`` (#145)."""

import pytest

from app.cli import EXIT_OK, EXIT_REFUSED, EXIT_SEND_FAILED, run_send_test_email
from app.services.email.render import RenderedEmail
from app.services.email.sender import SmtpAuthError


class _Sender:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.sent: list[tuple[str, RenderedEmail]] = []

    async def send(self, to_email: str, message: RenderedEmail) -> None:
        if self.error is not None:
            raise self.error
        self.sent.append((to_email, message))


async def test_the_test_email_is_sent_to_the_given_address(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sender = _Sender()

    code = await run_send_test_email(sender, "me@example.test")

    assert code == EXIT_OK
    assert sender.sent[0][0] == "me@example.test"
    assert "accepted" in capsys.readouterr().out


async def test_a_failure_is_reported_without_a_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sender = _Sender(SmtpAuthError("login rejected", smtp_code=535))

    code = await run_send_test_email(sender, "me@example.test")

    assert code == EXIT_SEND_FAILED
    assert "SmtpAuthError (SMTP 535): login rejected" in capsys.readouterr().err


@pytest.mark.parametrize("address", ["not-an-address", "a@b.test, c@d.test", "Name <a@b.test>", ""])
async def test_anything_but_one_plain_address_is_refused(address: str) -> None:
    sender = _Sender()

    assert await run_send_test_email(sender, address) == EXIT_REFUSED
    assert sender.sent == []
