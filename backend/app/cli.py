"""Operations commands: ``python -m app.cli <command>`` (``docker compose exec api ...``).

``grant-super-admin <email>`` is the break-glass way back in when every Super admin is gone
(docs/03-architecture/auth.md "Operations"). It needs shell access to the server and writes an
audit row every time.

``send-test-email <address>`` sends one message through the configured SMTP sender (Mailpit by
default, the temporary Gmail mailbox when ``SMTP_*`` is set) to check the credentials (#145). It
needs the same shell access, never touches the database and never prints the password.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_config
from app.db.session import create_engine, create_session_factory
from app.services.bootstrap import GrantOutcome, InvalidAuEmailError, grant_super_admin
from app.services.email.render import RenderedEmail
from app.services.email.sender import EmailSender, EmailSendError
from app.services.email.smtp import build_smtp_sender, is_plain_address

EXIT_OK = 0
EXIT_REFUSED = 2
EXIT_SEND_FAILED = 1

TEST_EMAIL = RenderedEmail(
    subject="AU Sports Booking: test email",
    text=(
        "This is a test email from AU Sports Booking.\n"
        "If you can read it, the SMTP settings work.\n"
    ),
)


async def run_grant_super_admin(session: AsyncSession, email: str) -> int:
    """Grant ``super_admin`` to ``email``, print what changed and return the exit code."""
    try:
        result = await grant_super_admin(session, email)
    except InvalidAuEmailError as exc:
        sys.stderr.write(f"Refused: {exc}\n")
        return EXIT_REFUSED
    if result.outcome == GrantOutcome.CREATED:
        sys.stdout.write(f"Created {result.user.email} as super_admin (not signed in yet).\n")
    elif result.outcome == GrantOutcome.PROMOTED:
        sys.stdout.write(f"Updated {result.user.email}:\n")
        for field, new_value in result.after.items():
            old_value = result.before.get(field)
            if old_value != new_value:
                sys.stdout.write(f"  {field}: {old_value} -> {new_value}\n")
    else:
        sys.stdout.write(f"{result.user.email} is already super_admin; nothing changed.\n")
    sys.stdout.write("Audit row SUPER_ADMIN_GRANTED_CLI written.\n")
    return EXIT_OK


async def _grant_super_admin_command(email: str) -> int:
    engine = create_engine(get_config().DATABASE_URL.get_secret_value())
    try:
        async with create_session_factory(engine)() as session:
            return await run_grant_super_admin(session, email)
    finally:
        await engine.dispose()


async def run_send_test_email(sender: EmailSender, address: str) -> int:
    """Send the test message to ``address`` and return the exit code (never prints secrets)."""
    if not is_plain_address(address):
        sys.stderr.write("Refused: give one plain email address.\n")
        return EXIT_REFUSED
    try:
        await sender.send(address, TEST_EMAIL)
    except EmailSendError as exc:
        code = f" (SMTP {exc.smtp_code})" if exc.smtp_code is not None else ""
        sys.stderr.write(f"Send failed: {type(exc).__name__}{code}: {exc}\n")
        return EXIT_SEND_FAILED
    sys.stdout.write(f"Test email accepted by the SMTP server for {address}.\n")
    return EXIT_OK


async def _send_test_email_command(address: str) -> int:
    return await run_send_test_email(build_smtp_sender(get_config()), address)


def build_parser() -> argparse.ArgumentParser:
    """The argument parser for ``python -m app.cli``."""
    parser = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    grant = commands.add_parser(
        "grant-super-admin",
        help="make an @ahduni.edu.in email a Super admin (creates the row if needed)",
    )
    grant.add_argument("email", help="the @ahduni.edu.in address")
    test_email = commands.add_parser(
        "send-test-email", help="send one test email to an address to check the SMTP settings"
    )
    test_email.add_argument("address", help="the recipient's email address")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return the process exit code."""
    args = build_parser().parse_args(argv)
    if args.command == "grant-super-admin":
        return asyncio.run(_grant_super_admin_command(args.email))
    if args.command == "send-test-email":
        return asyncio.run(_send_test_email_command(args.address))
    raise AssertionError(f"unhandled command {args.command!r}")  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
