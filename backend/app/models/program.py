"""Academic programmes students pick from at onboarding; names only (ADR-012)."""

from sqlalchemy import String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class Program(Base):
    """A programme (BTech, IMBA, ...) on the onboarding list; managed by Super admins.

    Informational only: the programme never drives verification expiry, which is a fixed renewal
    period (``system_settings.verification_validity_months``, ADR-012).
    """

    __tablename__ = "programs"
    __table_args__ = (UniqueConstraint("name", name="uq_programs_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(default=True, server_default=text("true"))
