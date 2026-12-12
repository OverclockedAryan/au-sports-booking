"""Academic programmes, used to compute a student's course-end verification expiry (ADR-003)."""

from sqlalchemy import CheckConstraint, SmallInteger, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Program(Base):
    """A programme (BTech, IMBA, ...) and its length in years; managed by Super admins."""

    __tablename__ = "programs"
    __table_args__ = (
        UniqueConstraint("name", name="uq_programs_name"),
        CheckConstraint("duration_years BETWEEN 1 AND 10", name="duration_years_range"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    duration_years: Mapped[int] = mapped_column(SmallInteger)
    is_active: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
