"""``python -m app.cli``: argument handling and refusals that never reach the database."""

import pytest
from pydantic import SecretStr

from app import cli
from app.cli import EXIT_REFUSED
from tests.conftest import make_test_config

# Port 1 on the loopback address refuses connections at once, so any connection attempt fails.
UNREACHABLE_URL = "postgresql+asyncpg://u:pw-sentinel@127.0.0.1:1/nowhere_test"


@pytest.fixture
def unreachable_database(monkeypatch: pytest.MonkeyPatch) -> None:
    config = make_test_config(DATABASE_URL=SecretStr(UNREACHABLE_URL))
    monkeypatch.setattr(cli, "get_config", lambda: config)


@pytest.mark.usefixtures("unreachable_database")
@pytest.mark.parametrize(
    "email",
    [
        "boss@gmail.com",
        "boss@ahduni.edu.in'; DROP TABLE users;--",
        "boss@ahduni.edu.in.evil.example",
        "",
        " ",
    ],
)
def test_main_refuses_a_non_au_email_before_connecting(
    capsys: pytest.CaptureFixture[str], email: str
) -> None:
    # Reaching the database would raise (nothing listens on port 1), so a clean exit code 2
    # shows the refusal happens before any connection.
    assert cli.main(["grant-super-admin", email]) == EXIT_REFUSED

    captured = capsys.readouterr()
    assert captured.err.startswith("Refused: ")
    assert captured.out == ""
    assert "pw-sentinel" not in captured.out + captured.err


@pytest.mark.parametrize(
    "argv",
    [[], ["grant-super-admin"], ["grant-super-admin", "a@ahduni.edu.in", "extra"], ["drop-db"]],
    ids=["no-command", "no-email", "extra-argument", "unknown-command"],
)
def test_bad_arguments_are_a_usage_error(
    capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli.main(argv)

    assert exc_info.value.code == 2
    assert "usage: python -m app.cli" in capsys.readouterr().err
