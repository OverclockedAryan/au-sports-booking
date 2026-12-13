"""Response schema for ``GET /programs`` (api-design.md)."""

from pydantic import BaseModel, ConfigDict


class ProgramOut(BaseModel):
    """One programme in the onboarding dropdown: a name to pick (no length, ADR-012)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
