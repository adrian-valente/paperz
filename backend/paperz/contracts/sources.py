"""External metadata sources (design §6.1-§6.3).

Producers: ``paperz.sources`` (``SourceClient`` implementations), ``paperz.pipeline.identifiers``
(``Identifier`` parsing).
Consumers: dedup/upsert, PDF fetching and the pipeline steps.
"""

from datetime import date
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from paperz.contracts.domain import SourceName
from paperz.contracts.errors import ServiceUnavailable


class IdKind(StrEnum):
    DOI = "doi"
    ARXIV = "arxiv"
    S2 = "s2"
    PMID = "pmid"
    PMCID = "pmcid"


class Identifier(BaseModel):
    """A normalized external identifier.

    Normalization rules (enforced by ``parse_identifier``, assumed by everyone else):
    - DOI: lowercase, no ``https://doi.org/`` or ``doi:`` prefix. bioRxiv/medRxiv papers are DOIs
      (``10.1101/...``) without version suffix.
    - arXiv: new style ``2101.00001`` or old style ``hep-th/9901001``, **without** version.
    - S2: the 40-hex-char paper id, lowercase.
    - PMID: digits only. PMCID: ``PMC`` + digits, uppercase prefix.
    """

    model_config = ConfigDict(frozen=True)

    kind: IdKind
    value: str

    def __str__(self) -> str:
        return f"{self.kind}:{self.value}"


class UnresolvedUrl(BaseModel):
    """A URL that could not be mapped to an ``Identifier`` without fetching it (the resolve step
    resolves it)."""

    model_config = ConfigDict(frozen=True)

    url: str


class ExternalIds(BaseModel):
    """All known identifiers of one paper. Mirrors the external-id columns of ``papers``."""

    doi: str | None = None
    arxiv_id: str | None = None
    s2_id: str | None = None
    pmid: str | None = None
    pmcid: str | None = None

    def identifiers(self) -> list[Identifier]:
        """Identifiers in matching priority order: DOI, arXiv, S2, PMID, PMCID (design §4.1)."""
        pairs = [
            (IdKind.DOI, self.doi),
            (IdKind.ARXIV, self.arxiv_id),
            (IdKind.S2, self.s2_id),
            (IdKind.PMID, self.pmid),
            (IdKind.PMCID, self.pmcid),
        ]
        return [Identifier(kind=kind, value=value) for kind, value in pairs if value]

    def is_empty(self) -> bool:
        return not self.identifiers()


class SourceAuthor(BaseModel):
    name: str
    s2_author_id: str | None = None
    orcid: str | None = None


class PdfCandidate(BaseModel):
    """A URL that may serve an open-access PDF. Unvalidated until the PDF fetch downloads it."""

    url: str
    source: SourceName
    license: str | None = None
    is_published_version: bool | None = None


class SourceRef(BaseModel):
    """One entry of a paper's reference list, as reported by a source."""

    ids: ExternalIds = Field(default_factory=ExternalIds)
    title: str | None = None
    year: int | None = None
    authors: list[str] = Field(default_factory=list)
    raw: str | None = None
    """Raw reference string, when the source provides one (e.g. Crossref unstructured)."""
    contexts: list[str] = Field(default_factory=list)
    """Citation-context sentences from the citing paper (S2 ``contexts``)."""
    intents: list[str] = Field(default_factory=list)
    is_influential: bool | None = None


class SourcePaper(BaseModel):
    """A paper record as returned by **one** source.

    Every field of the record comes from ``source``; merging several ``SourcePaper`` records and
    filling ``papers.field_sources`` is ``upsert_paper``'s job.
    """

    source: SourceName
    ids: ExternalIds
    title: str | None = None
    authors: list[SourceAuthor] = Field(default_factory=list)
    year: int | None = None
    publication_date: date | None = None
    venue: str | None = None
    abstract: str | None = None
    landing_url: str | None = None
    pdf_candidates: list[PdfCandidate] = Field(default_factory=list)
    references: list[SourceRef] | None = None
    """``None``: this source does not report references. ``[]``: it reports none."""
    reference_count: int | None = None


FieldSources = dict[str, SourceName]
"""Provenance per ``papers`` column, e.g. ``{"abstract": "s2", "venue": "crossref"}``."""


class SourceError(Exception):
    """Base class for source failures."""

    def __init__(self, source: SourceName, message: str) -> None:
        super().__init__(f"{source}: {message}")
        self.source = source


class SourceUnavailable(SourceError, ServiceUnavailable):
    """The source cannot be called right now (circuit breaker open, retries exhausted on
    429/5xx). The pipeline must **wait**, not fail: the step runner converts this (like any
    ``ServiceUnavailable``) into ``StepResult.defer(retry_after_s)`` without consuming a retry
    attempt (design §6.7)."""

    def __init__(self, source: SourceName, retry_after_s: float, message: str = "") -> None:
        super().__init__(source, message or f"unavailable, retry after {retry_after_s:.0f}s")
        self.retry_after_s = retry_after_s


class SourceClient(Protocol):
    """One external metadata source (S2, Crossref, arXiv, bioRxiv, PubMed). Implemented in
    ``paperz.sources``.

    Methods return ``None`` for "not found" and raise ``SourceUnavailable`` for transient
    unavailability; other ``SourceError``s are permanent failures for that request.
    """

    name: SourceName

    def supports(self, identifier: Identifier) -> bool:
        """Whether this source can look up papers by this kind of identifier."""
        ...

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None: ...

    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        """Batch lookup, same order as the input. Sources without a batch endpoint loop."""
        ...

    async def get_references(self, identifier: Identifier) -> list[SourceRef] | None:
        """All references (pagination handled inside). ``None`` when unsupported/not found."""
        ...


@runtime_checkable
class TitleMatchSource(Protocol):
    """A source that can find the single best paper for a free-text title query. Implemented by
    ``SemanticScholarClient`` (``GET /paper/search/match``); consumers check
    ``isinstance(client, TitleMatchSource)`` rather than ``hasattr`` (method-only, so
    ``issubclass`` works too)."""

    async def search_match(self, query: str) -> SourcePaper | None:
        """The best match for ``query``, or ``None`` when the source has none. Raises
        ``SourceUnavailable`` when the source cannot be called right now."""
        ...


class PdfCandidateProvider(Protocol):
    """Returns open-access PDF candidates for a paper, in the design §6.3 order (adjusted to the
    identifiers the paper has, design §17 Q6). Implemented by
    ``paperz.sources.SourcePdfCandidateProvider``, consumed by ``paperz.pipeline.pdf_fetch``."""

    async def pdf_candidates(self, ids: ExternalIds) -> list[PdfCandidate]: ...


class PdfResearchSchedule(BaseModel):
    """``settings['pdf.research']``: optional periodic re-search of open-access PDFs
    for needs_pdf papers. Off by default: a found PDF triggers a parse and a paid analysis. When
    enabled, papers whose last PDF search is older than ``interval_days`` are re-searched one at
    a time at the lowest queue priority."""

    enabled: bool = False
    interval_days: int = Field(default=30, ge=1, le=365)
