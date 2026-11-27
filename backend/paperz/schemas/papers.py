"""API schemas for papers and citations (design §4, §11).

This module is the API contract for the library and paper views (T10). Field names mirror the
``papers`` / ``authors`` / ``artifacts`` / ``citations`` tables (design §4); enums and external
IDs are reused from ``paperz.contracts`` so the API, the pipeline and the frontend generated
client all share one definition.
"""

from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

from paperz.contracts.domain import (
    ArtifactKind,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SourceName,
)
from paperz.contracts.sources import ExternalIds, FieldSources


class AuthorOut(BaseModel):
    """One author of a paper (``authors`` row joined through ``paper_authors``)."""

    id: UUID
    name: str
    s2_author_id: str | None = None
    orcid: str | None = None


class ArtifactOut(BaseModel):
    """One artifact of a paper (``artifacts`` row, design §4.1): landing URL, stored PDF, ..."""

    id: UUID
    kind: ArtifactKind
    url: str | None = None
    """External URL; stored files carry ``storage_key`` instead (served by ``/files/{id}``)."""
    storage_key: str | None = None
    sha256: str | None = None
    mime: str | None = None
    source: SourceName
    label: str | None = None


class PaperListItem(BaseModel):
    """One row of the library list (``GET /papers``). Everything the library table shows."""

    id: UUID
    title: str | None
    authors: list[AuthorOut]
    year: int | None
    venue: str | None
    status: PaperStatus
    pdf_status: PdfStatus
    is_seed: bool
    """True for papers a user added directly (depth 0); False for explored references."""
    min_depth: int
    """Shortest known path from a seed (0 for seeds, design §5/§6.6)."""
    citation_key: str | None
    citing_count: int = Field(default_factory=int)
    """How many in-library papers cite this one (``citations.cited_id = id`` rows; T8b computes
    it in the list endpoint so the needs-PDF page can sort by it without N queries). Always sent
    by the API; the default only keeps the field optional for hand-written clients."""
    created_at: datetime


class PaperQueueStatus(BaseModel):
    """Live queue state of one paper: its non-terminal ``queue_items`` row, if any (§6.7)."""

    item_id: UUID
    kind: QueueItemKind
    state: QueueItemState
    current_step: str | None = None
    """Step currently running (a ``StepName`` value); None unless ``state == running``."""
    priority: int
    depth: int
    position: int | None = None
    """1-based position among the pending (queued) items; None while running or terminal."""
    attempts: int = 0
    last_error: str | None = None
    enqueued_at: datetime
    started_at: datetime | None = None


class PaperDetail(BaseModel):
    """Full paper page (``GET /papers/{id}``)."""

    id: UUID
    title: str | None
    abstract: str | None = None
    authors: list[AuthorOut]
    year: int | None
    venue: str | None = None
    publication_date: date | None = None
    ids: ExternalIds
    citation_key: str | None = None
    is_seed: bool
    min_depth: int
    status: PaperStatus
    pdf_status: PdfStatus
    field_sources: FieldSources = Field(default_factory=dict)
    """Provenance per field, e.g. ``{"abstract": "s2", "venue": "crossref"}`` (design §13.1)."""
    artifacts: list[ArtifactOut] = Field(default_factory=list)
    queue: PaperQueueStatus | None = None
    discovered_from: UUID | None = None
    """The paper this one was discovered from during exploration, if any."""
    added_by: UUID | None = None
    created_at: datetime
    updated_at: datetime


class AddPaperRequest(BaseModel):
    """``POST /papers`` body: any pasted identifier or URL (DOI, arXiv, PubMed, ...)."""

    identifier: str = Field(min_length=1, max_length=2048)


class AddPaperResponse(BaseModel):
    paper: PaperDetail
    created: bool
    """False when the identifier resolved to a paper already in the library (no duplicate)."""


class PaperListResponse(BaseModel):
    """Cursor-paginated list. ``cursor`` is opaque; pass ``next_cursor`` back to continue."""

    items: list[PaperListItem]
    next_cursor: str | None = None


class CitationDirection(StrEnum):
    OUT = "out"
    """References of the paper (``citations.citing_id = paper``)."""
    IN = "in"
    """Papers in the library that cite this paper (``citations.cited_id = paper``)."""


class CitationTargetKind(StrEnum):
    LIBRARY = "library"
    """The cited paper is in the library with full metadata; ``cited`` is set."""
    STUB = "stub"
    """The cited paper exists as a stub row (created from a reference); ``cited`` is set."""
    UNRESOLVED = "unresolved"
    """The reference could not be resolved to a paper; only ``raw_reference`` is set."""


class CitationEdge(BaseModel):
    """One ``citations`` row (design §4.3), from the perspective of ``GET
    /papers/{id}/citations?direction=...``: ``citing`` is always in the library, ``cited`` is the
    other side (``direction=out``) or the requested paper itself (``direction=in``)."""

    id: UUID
    citing: PaperListItem
    cited: PaperListItem | None = None
    kind: CitationTargetKind
    raw_reference: str | None = None
    """Raw reference string for unresolved references (and as fallback for stubs)."""
    sources: list[SourceName] = Field(default_factory=list)
    contexts: list[str] = Field(default_factory=list)
    """Citation-context sentences from the citing paper, when a source provides them."""


class CitationsResponse(BaseModel):
    items: list[CitationEdge]
    next_cursor: str | None = None


class PdfUploadResponse(BaseModel):
    """``POST /papers/{id}/pdf`` result: the stored artifact and the updated paper."""

    paper: PaperDetail
    artifact: ArtifactOut
