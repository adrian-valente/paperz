"""API schemas for citation classifications and citation contexts (design §4.3, §6.5(d);
planning/2026-11-28-sprint-2.md T19).

``CitationEdge`` (in :mod:`paperz.schemas.papers`) carries the new sprint-2 fields built from
these models. Like paper types, a human-set citation type is never overwritten by reprocessing:
the effective rows are returned in ``types`` (``source == human`` wins) and the stored LLM rows
in ``llm_suggestion``.
"""

from pydantic import BaseModel, Field

from paperz.contracts.domain import ClassificationSource, SectionKind


class CitationTypeAssignment(BaseModel):
    """One ``citation_classifications`` row of an edge: which citation type, how confident, why,
    and who set it (``llm`` or ``human``)."""

    key: str
    """``citation_types.key``, e.g. ``uses_method``."""
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str | None = None
    source: ClassificationSource


class CitationContext(BaseModel):
    """One in-text citation context of an edge (``citations.contexts`` jsonb, design §4.3):
    the sentence, the section kind it occurs in, and the PDF page."""

    sentence: str
    section_kind: SectionKind | None = None
    page: int | None = None


class CitationPatchRequest(BaseModel):
    """``PATCH /citations/{id}`` body: the human citation-type override (design §11).

    Writes ``citation_classifications`` rows with ``source = human``; reprocessing never
    overwrites them, and the LLM's answer stays visible as ``llm_suggestion``.
    """

    types: list[str] = Field(min_length=1, description='citation-type keys, e.g. ["uses_method"]')
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    rationale: str | None = None
