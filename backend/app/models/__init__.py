"""SQLAlchemy ORM models for the AU Sports Booking database schema (M1).

Importing this package registers every table on ``Base.metadata``, which Alembic's env.py and the
test fixtures rely on. Add one import per model module here when you create it.
"""

from app.models.program import Program
from app.models.sport import Sport, Venue

__all__ = ["Program", "Sport", "Venue"]
