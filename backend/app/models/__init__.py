"""SQLAlchemy ORM models for the AU Sports Booking database schema (M1).

Importing this package registers every table on ``Base.metadata``, which Alembic's env.py and the
test fixtures rely on. Add one import per model module here when you create it.
"""

from app.models.admin_block import AdminBlock
from app.models.audit_log import AuditLog
from app.models.booking import Booking
from app.models.email_outbox import EmailOutbox
from app.models.program import Program
from app.models.sport import Sport, Venue
from app.models.system_settings import SystemSettings
from app.models.user import User

__all__ = [
    "AdminBlock",
    "AuditLog",
    "Booking",
    "EmailOutbox",
    "Program",
    "Sport",
    "SystemSettings",
    "User",
    "Venue",
]
