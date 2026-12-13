"""Response schema for ``GET /programs`` (api-design.md)."""

from pydantic import BaseModel, ConfigDict


class ProgramOut(BaseModel):
    """One programme in the onboarding dropdown: only what the frontend needs.

    A name only: programmes no longer carry a length (ADR-012).
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
