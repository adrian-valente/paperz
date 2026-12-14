"""API schemas for papers and citations (design §4, §11).

This module is the API contract for the library and paper views. Field names mirror the
``papers`` / ``authors`` / ``artifacts`` / ``citations`` tables (design §4); enums and external
IDs are reused from ``paperz.contracts`` so the API, the pipeline and the frontend generated
client all share one definition.

The paper-side label projections live here too — :class:`PaperLabelChip` (library rows),
:class:`PaperLabelOut` (``PaperDetail.labels``, flat) and :class:`LabeledPaperOut` (a label's
papers) — so :mod:`paperz.schemas.labels` can import them without a circular import (the same
direction as :mod:`paperz.schemas.queue`). The label/settings/backfill models are in
:mod:`paperz.schemas.labels`.
"""

from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from paperz.contracts.domain import (
    ArtifactKind,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SourceName,
)
from paperz.contracts.labels import PaperLabelSource
from paperz.contracts.sources import ExternalIds, FieldSources
from paperz.schemas.analysis import (
    AnalysisOutputOut,
    AnalysisStatus,
    ClassificationBasis,
    PaperClassificationOut,
    SectionOut,
    SummaryOut,
    TypeRef,
)
from paperz.schemas.citations import CitationContext, CitationTypeAssignment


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


class PaperLabelChip(BaseModel):
    """One label chip on a library row (``PaperListItem.labels``) —
    deliberately compact (id, name) so a 50-row page stays small."""

    id: UUID
    name: str


class PaperLabelOut(BaseModel):
    """One label assignment of a paper (``PaperDetail.labels``, a flat list)."""

    label_id: UUID
    name: str
    source: PaperLabelSource
    """Who put the label on the paper: ``human`` for a user add, ``llm`` for the labelling
    sub-step. Human rows are never modified by (re)labelling."""
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    """The LLM's confidence; ``None`` for human-added labels."""
    rationale: str | None = None
    """The LLM's one-line rationale; ``None`` for human-added labels."""
    basis: ClassificationBasis | None = None
    """What the LLM labelled from: ``full_text`` normally, ``abstract`` for a paper parked as
    ``needs_pdf`` (relabeled from the full text once the PDF is parsed, like the abstract-based
    type). ``None`` for human-added labels."""
    rejected: bool = False
    """True when a human removed the label from the paper: the row is then shown as removed,
    with ``source``/``confidence``/``rationale``/``basis`` carrying the stored LLM suggestion so
    the UI can offer "re-add" (the LLM never re-adds a human-removed label)."""


class PaperListItem(BaseModel):
    """One row of the library list (``GET /papers``). Everything the library table shows."""

    id: UUID
    title: str | None
    authors: list[AuthorOut]
    year: int | None
    venue: str | None
    status: PaperStatus
    pdf_status: PdfStatus
    in_library: bool
    """True for papers the user added to the library; False for references (papers created
    from a reference list)."""
    citation_key: str | None
    citing_count: int = Field(default_factory=int)
    """How many in-library papers cite this one (``citations.cited_id = id`` rows; computed
    in the list endpoint so the needs-PDF page can sort by it without N queries). Always sent
    by the API; the default only keeps the field optional for hand-written clients."""
    primary_type: TypeRef | None = None
    """The paper's effective primary type, when it has been classified;
    used for the type badge/column and the graph node color. ``None`` when not analyzed."""
    labels: list[PaperLabelChip] = Field(default_factory=list)
    """The paper's current label chips (one per label,
    compact). Empty until the paper is labelled."""
    pdf_searched_at: datetime | None = None
    """When the ``pdf_search`` step last ran a search for this paper (found or
    not); ``None`` = never recorded (searched before the column existed). The needs-PDF page shows
    it as "last searched"."""
    created_at: datetime


class LabeledPaperOut(BaseModel):
    """One paper carrying a label (``GET /labels/{label_id}``): the
    library row plus the label assignment (source, confidence, rationale, basis, rejected)."""

    paper: PaperListItem
    source: PaperLabelSource
    rejected: bool = False
    """True when a human removed the label from this paper (``paper_labels.rejected``)."""
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    rationale: str | None = None
    basis: ClassificationBasis | None = None
    """``abstract`` when the LLM labelled the paper from title + abstract only (no PDF yet)."""


class PaperQueueStatus(BaseModel):
    """Live queue state of one paper (§6.7): its open ``queue_items`` row (``queued`` /
    ``running`` / ``parked``), else its most recent ``failed`` row (so the page can show the
    error with a retry); ``None`` when the paper has neither."""

    item_id: UUID
    kind: QueueItemKind
    state: QueueItemState
    current_step: str | None = None
    """Step currently running (a ``StepName`` value); None unless ``state == running``."""
    priority: int
    position: int | None = None
    """1-based position among the pending (queued) items; None while running, parked, failed or
    terminal."""
    attempts: int = 0
    last_error: str | None = None
    enqueued_at: datetime
    started_at: datetime | None = None


class ReaderInfo(BaseModel):
    """The stored PDF the reader (``/papers/{id}/read``) opens — the paper's **current PDF**,
    picked the way the parse step picks the PDF it parses
    (:func:`paperz.pipeline.steps.parse.select_pdf_artifact`): among the paper's ``kind = pdf``
    artifacts with a ``storage_key``, non-preprint sources (arXiv/bioRxiv) first, then the most
    recently added."""

    # Field docstrings become OpenAPI descriptions (the frontend codes against this).
    model_config = ConfigDict(use_attribute_docstrings=True)

    artifact_id: UUID
    """The ``artifacts`` row of that PDF (served by ``/files/{artifact_id}``)."""
    mime: str | None = None
    """The stored PDF's MIME type (``application/pdf``)."""
    page_count: int | None = None
    """Pages of the stored PDF, when known (from the parse); ``None`` until parsed."""


class ReferenceCounts(BaseModel):
    """Aggregate counts of a paper's references (``citations`` rows where the
    paper is the citing side), so the paper page's collapsed References row shows a preview
    without loading the edge list (``GET /papers/{id}`` → ``PaperDetail.reference_counts``).
    """

    model_config = ConfigDict(use_attribute_docstrings=True)

    total: int = Field(default_factory=int)
    """All citation edges where the paper is the citing side (``citations.citing_id``)."""
    linked: int = Field(default_factory=int)
    """Of which ``cited_id`` is not NULL (the reference resolved to a paper row)."""
    in_library: int = Field(default_factory=int)
    """Of which the cited paper is in the library (the library predicate,
    :func:`paperz.search.scope.library_predicate`)."""
    unresolved: int = Field(default_factory=int)
    """``cited_id`` is NULL and the edge is not a web reference — shown as written
    (``raw_reference``). ``total == linked + web + unresolved``."""
    web: int = Field(default_factory=int)
    """Of the raw edges, how many are **web references** (``search_status = 'web'``: a
    non-scholarly link that is not a PDF — blogs, GitHub, Hugging Face, press): never searched,
    shown with their title as written, their domain and an Open link."""
    searching: int = Field(default_factory=int)
    """Of the raw edges, how many are ``pending`` — waiting for the background
    ``reference-search`` job's title search (``searching <= unresolved``)."""
    unprocessed: int = Field(default_factory=int)
    """Cited papers (linked references, self-citations excluded) that are not in the library —
    the reference pages with an "Add to library" button (references are never processed
    automatically)."""
    by_type: dict[str, int] = Field(default_factory=dict)
    """Citation-type key → number of edges with that **effective** type (a ``human``
    classification overrides the LLM ones for its edge; an edge may count under several
    types). Keys of active citation types only."""


class LibraryCounts(BaseModel):
    """The sidebar's preset counts (``GET /papers/counts``) — one aggregate
    answer over the library, no per-label loop."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    all: int = Field(default_factory=int)
    """Library papers (``papers.in_library``)."""
    needs_pdf: int = Field(default_factory=int)
    """Library papers with ``status = needs_pdf``."""
    labels: dict[UUID, int] = Field(default_factory=dict)
    """Library papers per **effective** label (:mod:`paperz.labels.effective`: human overrides,
    rejected excluded, merged labels counted on their merge target); only labels with at least
    one paper appear."""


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
    in_library: bool
    status: PaperStatus
    pdf_status: PdfStatus
    field_sources: FieldSources = Field(default_factory=dict)
    """Provenance per field, e.g. ``{"abstract": "s2", "venue": "crossref"}`` (design §13.1)."""
    artifacts: list[ArtifactOut] = Field(default_factory=list)
    artifacts_by_kind: dict[ArtifactKind, list[ArtifactOut]] = Field(default_factory=dict)
    """The same artifacts grouped by ``kind`` (datasets, code, ...),
    for the paper page's grouped rendering. Additive to ``artifacts``, which stays the flat
    list."""
    classification: PaperClassificationOut | None = None
    """Effective paper type (human override wins, with the LLM answer in
    ``llm_suggestion``); ``None`` until the paper is classified, and always ``None`` for a
    reference (``in_library = false``)."""
    summary: SummaryOut | None = None
    """The type-directed summary; ``None`` until analyzed, and always ``None`` for a
    reference."""
    sections: list[SectionOut] = Field(default_factory=list)
    """The parsed section outline (ordinal, kind, heading, pages); empty for a reference."""
    analysis_status: AnalysisStatus | None = None
    """``not_started | running | done | stale | failed``; ``None`` for a reference
    (``in_library = false``), whose stored analysis is hidden, not shown."""
    analysis_outputs: list[AnalysisOutputOut] = Field(default_factory=list)
    """Per-output staleness of the analysis (empty for a reference) (one entry per ``analyze``
    sub-step: type, summary, citation types, artifacts, embeddings), each with the input that
    changed (prompt version / taxonomy version / model / inputs) — computed with the same rules
    the analyze sub-steps use for ``is_current``. The paper page marks each output individually
    instead of one global stale banner."""
    labels: list[PaperLabelOut] = Field(default_factory=list)
    """The paper's labels (flat; empty for a reference), each with
    source (llm/human), confidence, rationale, basis and the removed marker for labels a human
    removed (shown with the LLM suggestion, so the UI can offer "re-add")."""
    queue: PaperQueueStatus | None = None
    """The paper's live queue status; always ``None`` for a reference (nothing is ever
    enqueued for one)."""
    reader: ReaderInfo | None = None
    """The stored PDF the reader opens, or ``None`` when
    the paper has no stored PDF (the paper page then shows why and links to the upload);
    always ``None`` for a reference."""
    annotation_count: int = 0
    """How many annotations the paper has (all PDFs); always 0 for a reference."""
    reference_counts: ReferenceCounts | None = Field(
        default=None,
        description=(
            "Aggregate counts of the paper's references (total / linked / "
            "in-library / unresolved / per effective citation type), so the collapsed "
            "References row shows a preview without loading the edge list. ``None`` for a "
            "reference (``in_library = false``): the reference page has no References section."
        ),
    )
    cited_by_count: int = Field(
        default_factory=int,
        description=(
            "Edges where the paper is cited and the citing paper is in the "
            "library (the library predicate) — the collapsed Cited-by row's count."
        ),
    )
    note_preview: str | None = Field(
        default=None,
        description=(
            "The CURRENT user's note on the paper "
            "(``user_paper_state.note_md``): its first non-empty line as plain text, at most 140 "
            "characters; ``None`` when the user has no note (and always ``None`` for a reference). "
            "Another user's note never appears."
        ),
    )
    discovered_from: UUID | None = None
    """The library paper whose reference list first listed this one, if any."""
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


class AddToLibraryResponse(BaseModel):
    """``POST /papers/{id}/library``: the paper, now in the library."""

    paper: PaperDetail


class PaperPatchRequest(BaseModel):
    """``PATCH /papers/{id}`` body (design §11): human overrides on the paper.

    The paper-type override writes a ``paper_classifications`` row with
    ``source = human``, which reprocessing never overwrites (the LLM answer stays visible as
    ``llm_suggestion`` in the detail response). Setting ``primary_type = null`` clears the human
    override, making the LLM classification effective again.
    """

    primary_type: str | None = None
    """``paper_types.key`` of the human-chosen primary type; ``None`` clears the override."""
    secondary_types: list[str] | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    rationale: str | None = None


class PaperListSort(StrEnum):
    """The orders of the library list (``GET /papers?sort=``).

    - ``recent`` (default): newest first (``created_at`` descending).
    - ``year_desc`` / ``year_asc``: by publication year, then title; papers without a year last.
    - ``title``: alphabetic by title (case- and accent-insensitive); titles that do not start
      with a Latin letter (digits, punctuation, other scripts) after Z, untitled papers last.
    - ``author``: alphabetic by the first author's family name (the last word of the stored
      name, or the part before a comma), then title; names that do not start with a Latin
      letter after Z, papers without authors last.

    Ties always end on the paper id, so the order is total and the keyset cursor exact."""

    RECENT = "recent"
    YEAR_DESC = "year_desc"
    YEAR_ASC = "year_asc"
    TITLE = "title"
    AUTHOR = "author"


class PaperListResponse(BaseModel):
    """Cursor-paginated list. ``cursor`` is opaque; pass ``next_cursor`` back to continue (with
    the same ``sort``). ``GET /papers`` uses a keyset cursor: pages never repeat
    or skip a row, even when papers arrive between two page requests."""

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
    """The cited paper is a reference (a stub row created from a reference list, not in the
    library); ``cited`` is set."""
    UNRESOLVED = "unresolved"
    """The reference could not be resolved to a paper; only ``raw_reference`` is set."""
    WEB = "web"
    """A web reference (``search_status = 'web'``): a raw edge whose link is on a
    non-scholarly host and is not a PDF — shown with its title as written, its domain and an
    Open link; never searched."""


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
    raw_title: str | None = None
    """The unresolved reference's title (``citations.raw_title``, or parsed from
    ``raw_reference`` at read time when the column is NULL) — shown in place of the paper title
    for unresolved edges."""
    raw_year: int | None = None
    """The unresolved reference's year (``citations.raw_year`` / read-time fallback)."""
    raw_authors: str | None = None
    """The unresolved reference's authors as a short display form, e.g.
    ``"A. Radford, J. W. Kim et al."`` (``citations.raw_authors`` / read-time fallback)."""
    raw_venue: str | None = None
    """The unresolved reference's venue (``citations.raw_venue``; NULL when no source gave
    one)."""
    raw_url: str | None = None
    """The reference's http(s) URL (``citations.raw_url``) — the link an unresolved edge
    offers; ``None`` means the frontend falls back to a title search."""
    display_title: str | None = None
    """The server-side display title of the reference — what the paper wrote: the S2/stub
    title when linked and present, else GROBID's title, else a title parsed from
    ``raw_reference``, else "authors (year)", else the URL's host and path
    (:func:`paperz.references.display.display_title`). The frontend never shows "Unresolved
    reference" or "(untitled)" when this (or any raw field) is known."""
    sources: list[SourceName] = Field(default_factory=list)
    contexts: list[str] = Field(default_factory=list)
    """Citation-context sentences from the citing paper, when a source provides them."""
    context_details: list[CitationContext] = Field(default_factory=list)
    """The same contexts structured (sentence, section kind, page) as
    stored in ``citations.contexts`` (design §4.3); ``contexts`` stays the plain-sentence
    projection of it for back-compatibility."""
    types: list[CitationTypeAssignment] = Field(default_factory=list)
    """The edge's effective citation classifications (design §4.3/§6.5(d)) — human
    rows win over LLM rows. Empty until classified."""
    search_pending: bool = Field(default_factory=bool)
    """True when the edge is a raw edge still waiting for the background ``reference-search``
    job (``search_status = 'pending'``) — the frontend shows it as "looking it up…".
    ``default_factory`` (not ``= False``) keeps the field optional in the generated TS client,
    like the other additive fields."""
    human_override: bool = Field(default_factory=bool)
    """True when a human set the edge's types (``source = human`` rows exist).
    ``default_factory`` (not ``= False``) keeps the field optional in the generated TS client,
    like the other additive fields."""
    llm_suggestion: list[CitationTypeAssignment] = Field(default_factory=list)
    """The stored LLM classification, shown next to a human override."""


class CitationsResponse(BaseModel):
    items: list[CitationEdge]
    next_cursor: str | None = None


class PdfUploadResponse(BaseModel):
    """``POST /papers/{id}/pdf`` result: the stored artifact and the updated paper."""

    paper: PaperDetail
    artifact: ArtifactOut


class PdfResearchRequest(BaseModel):
    """``POST /papers/pdf-research`` body (admin): re-search open-access PDFs for all ``needs_pdf``
    papers."""

    estimate_only: bool = True
    """``true`` (default): only count the papers a re-search would cover (those not already
    queued/running); ``false``: enqueue them, one queue item each at the lowest
    priority."""


class PdfResearchResponse(BaseModel):
    """``POST /papers/pdf-research`` response."""

    estimate_only: bool
    papers: int = Field(ge=0)
    """How many ``needs_pdf`` papers the re-search covers (papers already queued or
    running are skipped)."""
    enqueued: int | None = None
    """Set when ``estimate_only=false``: how many queue items were enqueued (``papers``)."""


class PdfResearchOneResponse(BaseModel):
    """``POST /papers/{id}/pdf-research`` response: whether the re-search was enqueued."""

    paper_id: UUID
    enqueued: bool
    skipped: str | None = None
    """When ``enqueued`` is false: why (the paper already has a queued/running item). Idempotent:
    asking again while the search is queued just reports the skip."""


#: Maximum length of a human note (design §4.6 ``user_paper_state.note_md``). A
#: ``PUT /papers/{id}/notes`` body above this is rejected with 422 by the schema.
MAX_NOTE_MD_CHARS = 100_000


class PaperNote(BaseModel):
    """``GET/PUT /papers/{id}/notes`` response: the **caller's own** note on the paper (design
    §4.6 ``user_paper_state.note_md``). Notes are private to their author — the API never returns
    or modifies another user's note."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    note_md: str | None
    """The note (Markdown), or ``None`` when the caller has no note on this paper (never created,
    or cleared with a whitespace-only save)."""
    updated_at: datetime | None
    """When the caller's note was last saved; ``None`` when there is no row yet."""


class PaperNoteUpdate(BaseModel):
    """``PUT /papers/{id}/notes`` body: the caller's note on the paper. Upserts the caller's
    ``user_paper_state`` row, leaving ``starred`` / ``read_status`` untouched (defaulted on
    insert). A whitespace-only ``note_md`` clears the note (stored as ``NULL``)."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    note_md: str = Field(max_length=MAX_NOTE_MD_CHARS)
    """The note (Markdown); at most ``MAX_NOTE_MD_CHARS`` characters (422 above). Whitespace-only
    clears the note."""


class PaperDeletionImpact(BaseModel):
    """``GET /papers/{id}/deletion-impact``: what deleting the paper would lose — the confirm
    dialog's content. One query per count server-side (no N+1)."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    title: str | None
    """The paper's title; ``None`` for an untitled paper (then ``landing_url`` says what it is)."""
    landing_url: str | None
    """The paper's ``landing_url`` artifact URL; ``None`` when it has none. Shown for untitled
    papers (e.g. a failed add whose landing URL could not be resolved)."""
    annotations: int
    """Total annotations on the paper's PDFs (all users)."""
    annotations_by_others: int
    """Annotations by users other than the caller."""
    has_own_note: bool
    """The caller has a note on the paper."""
    other_notes: list[UUID]
    """The other users who have a note on the paper (their notes go with it too)."""
    labels: list[PaperLabelChip]
    """The paper's effective labels (human overrides, rejected excluded, merges resolved)."""
    citing_library_papers: list[UUID]
    """The library papers that cite it — they keep the reference as written (their ``citations``
    rows keep the raw fields, ``cited_id`` is set to NULL)."""
    processing: bool
    """True while a queue item of the paper is ``running`` (then ``DELETE`` answers 409)."""
