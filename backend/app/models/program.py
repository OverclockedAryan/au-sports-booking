"""Academic programmes: the list a student picks from at onboarding (names only, ADR-012)."""

from sqlalchemy import String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Program(Base):
    """A programme (BTech, IMBA, ...); managed by Super admins.

    It has no length: ``verified_until`` never depends on the programme (ADR-012, #148).
    """

    __tablename__ = "programs"
    __table_args__ = (UniqueConstraint("name", name="uq_programs_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
