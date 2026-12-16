"""PDF parsing contract (design §4.2, §6.4).

Producers: the ``GrobidClient`` implementation in ``paperz.parsing.client`` and the TEI parser
``paperz.parsing.tei.parse_tei(tei: str) -> ParsedDocument``.
Consumers: the parse step, the mock GROBID (``paperz.devtools.mock_grobid``).

The parse step stores the raw TEI in the blob store and the ``ParsedDocument`` in
``paper_texts`` / ``paper_sections`` / ``chunks`` / ``citations.contexts``; later steps read the
database, never this object.
"""

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from paperz.contracts.domain import SectionKind
from paperz.contracts.errors import ServiceUnavailable


class ParsedSection(BaseModel):
    """One body section, in document order. Subsections are flattened (``heading`` keeps the
    GROBID heading text, ``number`` its numbering such as ``"3.1"`` when present)."""

    model_config = ConfigDict(frozen=True)

    ordinal: int
    kind: SectionKind
    heading: str | None = None
    number: str | None = None
    text: str
    page_from: int | None = None
    page_to: int | None = None


class ParsedReference(BaseModel):
    """One bibliography entry. ``key`` is GROBID's ``xml:id`` (e.g. ``"b12"``), which
    ``CitationMention.reference_key`` points to."""

    model_config = ConfigDict(frozen=True)

    key: str
    raw: str | None = None
    title: str | None = None
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    venue: str | None = None
    volume: str | None = None
    """``biblScope unit="volume"`` text, as written (``"73"``; non-numeric values such as
    ``"e1001"`` or ``"S12"`` are kept as text)."""
    first_page: str | None = None
    """First page of the reference: the ``from`` attribute of ``biblScope unit="page"``, else
    the first number of the scope's text split on a dash."""
    last_page: str | None = None
    """Last page: the ``to`` attribute of ``biblScope unit="page"``, else the last number of
    the scope's text split on a dash."""
    doi: str | None = None
    arxiv_id: str | None = None
    pmid: str | None = None
    url: str | None = None
    """The first http(s) URL of the reference — the ``target`` of a ``<ptr>`` or
    ``<ref type="url">``, or an ``<idno type="URL">`` of the ``biblStruct``. Used to link an
    unresolved reference; ``None`` when the reference carries no URL."""


class CitationMention(BaseModel):
    """One in-text citation of a reference: the sentence it occurs in and where. A range such
    as ``[3-5]`` produces one mention per reference."""

    model_config = ConfigDict(frozen=True)

    reference_key: str
    sentence: str
    section_ordinal: int | None = None
    section_kind: SectionKind = SectionKind.OTHER
    page: int | None = None


class ParsedFigureBBox(BaseModel):
    """The bounding box of a figure's **caption** on one page (GROBID gives no coordinates on
    ``figure`` itself — paperz asks for ``s``/``ref``/``head`` only): the union of the caption
    sentences' boxes on that page, ``{page, x, y, w, h}`` in PDF points, origin top-left."""

    model_config = ConfigDict(frozen=True)

    page: int
    x: float
    y: float
    w: float
    h: float


class ParsedFigure(BaseModel):
    """One ``<figure>`` (or ``<figure type="table">``) of the document, in document order.

    ``label`` is the ``<label>`` text, else the number in the ``<head>`` (``"Figure 3 :"`` ->
    ``"3"``); ``None`` when neither carries one. ``caption`` is the whitespace-normalized
    ``figDesc`` text (kept as is when it repeats the head, ``"Figure 1: …"``). ``page`` is the
    first page of the caption sentences' coords, ``bbox`` their union on that page — both
    ``None`` when the caption has no coordinates. Noise entries (neither a label nor a caption)
    are skipped by the parser and never appear here.
    """

    model_config = ConfigDict(frozen=True)

    ordinal: int
    kind: Literal["figure", "table"]
    label: str | None = None
    caption: str | None = None
    page: int | None = None
    bbox: ParsedFigureBBox | None = None


class ParsedDocument(BaseModel):
    """Everything the parse step needs from one GROBID run."""

    model_config = ConfigDict(frozen=True)

    title: str | None = None
    abstract: str | None = None
    sections: list[ParsedSection] = Field(default_factory=list)
    references: list[ParsedReference] = Field(default_factory=list)
    mentions: list[CitationMention] = Field(default_factory=list)
    figures: list[ParsedFigure] = Field(default_factory=list)
    """Figures and tables with their captions, in document order (sprint 7, lane F1)."""
    grobid_version: str | None = None


class GrobidResult(BaseModel):
    """Raw output of ``processFulltextDocument``."""

    model_config = ConfigDict(frozen=True)

    tei: str
    grobid_version: str | None = None


class GrobidUnavailable(ServiceUnavailable):
    """GROBID is down, busy (503) or timing out after retries: the step defers."""

    def __init__(self, retry_after_s: float, message: str = "") -> None:
        super().__init__(message or f"grobid unavailable, retry after {retry_after_s:.0f}s")
        self.retry_after_s = retry_after_s


class GrobidRejected(Exception):
    """GROBID cannot process this PDF (corrupt, encrypted, not a PDF). Permanent for this file:
    the parse step fails the item with a clear message instead of retrying."""


class GrobidClient(Protocol):
    """Calls GROBID's ``processFulltextDocument`` (sentence segmentation and coordinates for
    ``s``/``ref``/``head`` enabled, citation/header consolidation disabled: references are
    resolved by paperz itself). Raises ``GrobidUnavailable`` or ``GrobidRejected``."""

    async def process_fulltext(self, pdf: bytes) -> GrobidResult: ...
