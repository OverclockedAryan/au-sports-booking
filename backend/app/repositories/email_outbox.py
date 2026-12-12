"""Queue emails in ``email_outbox`` (ADR-005). Flushes only: the calling service commits."""

from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.jsonb import to_jsonb_object
from app.models.email_outbox import EmailOutbox
from app.models.enums import EmailTemplate


async def enqueue_email(
    session: AsyncSession,
    *,
    to_email: str,
    template: EmailTemplate,
    payload: Mapping[str, object],
) -> EmailOutbox:
    """Add a ``PENDING`` email to the caller's transaction and flush it.

    Call it in the same transaction as the change that triggers the email, so both commit or
    neither does. ``payload`` holds only the template's variables; dates, datetimes (as IST),
    UUIDs and enum members are stored as JSON strings.
    """
    email = EmailOutbox(
        to_email=to_email,
        template=EmailTemplate(template),
        payload=to_jsonb_object(payload),
    )
    session.add(email)
    await session.flush()
    return email
