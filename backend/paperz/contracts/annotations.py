"""PDF annotation vocabulary (design §4.6, §9.3; planning/2026-12-04-sprint-4.md).

Shared by T40 (schema and API contract), T45 (annotations service) and T47 (annotations UI).

Geometry: an annotation lives on one ``page`` (1-based) of one PDF artifact. Its ``rects`` are
normalized to that page's box at rotation 0 -- ``x0, y0, x1, y1`` in ``[0, 1]`` with the origin at
the top-left corner -- so they are independent of the zoom level. A text highlight usually has one
rect per line.
"""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "MAX_NOTE_CHARS",
    "MAX_QUOTE_CHARS",
    "MAX_RECTS",
    "AnnotationAction",
    "AnnotationColor",
    "NormalizedRect",
]


class AnnotationColor(StrEnum):
    """Highlight palette. The meaning of each color is the user's."""

    YELLOW = "yellow"
    GREEN = "green"
    BLUE = "blue"
    PINK = "pink"
    PURPLE = "purple"


class AnnotationAction(StrEnum):
    """What happened to an annotation (the ``AnnotationChanged`` event)."""

    CREATED = "created"
    UPDATED = "updated"
    DELETED = "deleted"


class NormalizedRect(BaseModel):
    """One rectangle on a page, as fractions of the page box at rotation 0 (origin top-left)."""

    model_config = ConfigDict(frozen=True)

    x0: float = Field(ge=0.0, le=1.0)
    y0: float = Field(ge=0.0, le=1.0)
    x1: float = Field(ge=0.0, le=1.0)
    y1: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _ordered(self) -> "NormalizedRect":
        if not (self.x0 < self.x1 and self.y0 < self.y1):
            raise ValueError("a rect needs x0 < x1 and y0 < y1")
        return self


MAX_RECTS = 200
MAX_QUOTE_CHARS = 5_000
MAX_NOTE_CHARS = 10_000
