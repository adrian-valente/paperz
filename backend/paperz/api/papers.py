"""Papers and citations API (design §11). Owned by T8a/T8b (planning/2026-11-26-sprint.md).

T8a ships **stub routes**: every handler below returns fixed, schema-valid example data with
fixed UUIDs and never touches the database, so the frontend (T10) can be built against the
contract before T8b lands the real implementations. T8b replaces the handler bodies; the paths,
request/response models and status codes are the contract and must not change.
"""

from datetime import UTC, date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi import status as http_status

from paperz.contracts.blobstore import content_key, sha256_hex
from paperz.contracts.domain import (
    ArtifactKind,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SourceName,
)
from paperz.contracts.sources import ExternalIds
from paperz.schemas.papers import (
    AddPaperRequest,
    AddPaperResponse,
    ArtifactOut,
    AuthorOut,
    CitationDirection,
    CitationEdge,
    CitationsResponse,
    CitationTargetKind,
    PaperDetail,
    PaperListItem,
    PaperListResponse,
    PaperQueueStatus,
    PdfUploadResponse,
)

router = APIRouter(tags=["papers"])

# ---------------------------------------------------------------------------
# Stub example data (T8a). Fixed ids so the stubs and the tests agree.
# ---------------------------------------------------------------------------

SEED_PAPER_ID = UUID("11111111-1111-4111-8111-111111111111")
REFERENCE_PAPER_ID = UUID("22222222-2222-4222-8222-222222222222")
STUB_PAPER_ID = UUID("33333333-3333-4333-8333-333333333333")
DEPTH2_PAPER_ID = UUID("44444444-4444-4444-8444-444444444444")
NEXT_PAPER_ID = UUID("55555555-5555-4555-8555-555555555555")
EXPLORATION_RUN_ID = UUID("66666666-6666-4666-8666-666666666666")
RUNNING_ITEM_ID = UUID("77777777-7777-4777-8777-777777777777")
NEXT_ITEM_ID = UUID("88888888-8888-4888-8888-888888888888")
SECOND_ITEM_ID = UUID("99999999-9999-4999-8999-999999999999")
EXAMPLE_USER_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")

STUB_T0 = datetime(2026, 11, 20, 9, 30, 0, tzinfo=UTC)
STUB_T1 = datetime(2026, 11, 21, 14, 5, 0, tzinfo=UTC)
STUB_T2 = datetime(2026, 11, 24, 8, 12, 0, tzinfo=UTC)
STUB_T3 = datetime(2026, 11, 25, 17, 45, 0, tzinfo=UTC)
STUB_T4 = datetime(2026, 11, 26, 10, 2, 0, tzinfo=UTC)

_S2_ID = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0"


def _authors() -> dict[str, list[AuthorOut]]:
    return {
        "vaswani": [
            AuthorOut(
                id=UUID("b0b0b0b0-0000-4000-8000-000000000001"),
                name="Ashish Vaswani",
                s2_author_id="1741101",
                orcid="0000-0001-0002-0003",
            ),
            AuthorOut(
                id=UUID("b0b0b0b0-0000-4000-8000-000000000002"),
                name="Noam Shazeer",
                s2_author_id="2262183",
            ),
            AuthorOut(
                id=UUID("b0b0b0b0-0000-4000-8000-000000000003"),
                name="Niki Parmar",
            ),
        ],
        "he": [
            AuthorOut(
                id=UUID("b0b0b0b0-0000-4000-8000-000000000004"),
                name="Kaiming He",
                s2_author_id="2010716",
                orcid="0000-0002-3803-6897",
            ),
            AuthorOut(
                id=UUID("b0b0b0b0-0000-4000-8000-000000000005"),
                name="Xiang Zhang",
            ),
        ],
    }


def _landing(url: str, source: SourceName) -> ArtifactOut:
    return ArtifactOut(
        id=UUID("c0c0c0c0-0000-4000-8000-000000000001"),
        kind=ArtifactKind.LANDING_URL,
        url=url,
        source=source,
    )


def _pdf_artifact() -> ArtifactOut:
    return ArtifactOut(
        id=UUID("c0c0c0c0-0000-4000-8000-000000000002"),
        kind=ArtifactKind.PDF,
        storage_key="pdf/9f/86/d0/9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00.pdf",
        sha256="9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        mime="application/pdf",
        source=SourceName.UNPAYWALL,
        label="Publisher PDF",
    )


def list_item_of(detail: PaperDetail) -> PaperListItem:
    return PaperListItem(
        id=detail.id,
        title=detail.title,
        authors=detail.authors,
        year=detail.year,
        venue=detail.venue,
        status=detail.status,
        pdf_status=detail.pdf_status,
        is_seed=detail.is_seed,
        min_depth=detail.min_depth,
        citation_key=detail.citation_key,
        created_at=detail.created_at,
    )


def example_papers() -> list[PaperDetail]:
    """The stub library: one seed, one in-library reference, one stub, two explored papers."""
    authors = _authors()
    seed = PaperDetail(
        id=SEED_PAPER_ID,
        title="Attention Is All You Need",
        abstract=(
            "The dominant sequence transduction models are based on complex recurrent or "
            "convolutional neural networks that include an encoder and a decoder. We propose "
            "a new simple network architecture, the Transformer, based solely on attention "
            "mechanisms, dispensing with recurrence and convolutions entirely."
        ),
        authors=authors["vaswani"],
        year=2017,
        venue="NeurIPS",
        publication_date=date(2017, 12, 6),
        ids=ExternalIds(doi="10.48550/arxiv.1706.03762", arxiv_id="1706.03762", s2_id=_S2_ID),
        citation_key="vaswani2017attention",
        is_seed=True,
        min_depth=0,
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
        field_sources={
            "title": SourceName.S2,
            "abstract": SourceName.S2,
            "venue": SourceName.CROSSREF,
            "year": SourceName.ARXIV,
        },
        artifacts=[
            _landing("https://arxiv.org/abs/1706.03762", SourceName.ARXIV),
            _pdf_artifact(),
        ],
        queue=None,
        discovered_from=None,
        added_by=EXAMPLE_USER_ID,
        created_at=STUB_T0,
        updated_at=STUB_T3,
    )
    reference = PaperDetail(
        id=REFERENCE_PAPER_ID,
        title="Deep Residual Learning for Image Recognition",
        abstract=(
            "Deeper neural networks are more difficult to train. We present a residual learning "
            "framework to ease the training of networks that are substantially deeper than those "
            "used previously."
        ),
        authors=authors["he"],
        year=2016,
        venue="CVPR",
        publication_date=date(2016, 6, 27),
        ids=ExternalIds(doi="10.1109/cvpr.2016.90", pmid="26952980"),
        citation_key="he2016deep",
        is_seed=False,
        min_depth=1,
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
        field_sources={"title": SourceName.S2, "venue": SourceName.CROSSREF},
        artifacts=[_landing("https://doi.org/10.1109/cvpr.2016.90", SourceName.CROSSREF)],
        queue=None,
        discovered_from=SEED_PAPER_ID,
        added_by=None,
        created_at=STUB_T1,
        updated_at=STUB_T3,
    )
    stub = PaperDetail(
        id=STUB_PAPER_ID,
        title="Graph Representation Learning with Transformers",
        abstract=None,
        authors=[AuthorOut(id=UUID("b0b0b0b0-0000-4000-8000-000000000006"), name="Chen Xu")],
        year=2021,
        venue=None,
        publication_date=None,
        ids=ExternalIds(),
        citation_key=None,
        is_seed=False,
        min_depth=1,
        status=PaperStatus.QUEUED,
        pdf_status=PdfStatus.UNKNOWN,
        field_sources={"title": SourceName.S2},
        artifacts=[],
        queue=PaperQueueStatus(
            item_id=SECOND_ITEM_ID,
            kind=QueueItemKind.PROCESS,
            state=QueueItemState.QUEUED,
            current_step=None,
            priority=40,
            depth=1,
            position=1,
            attempts=0,
            last_error=None,
            enqueued_at=STUB_T3,
            started_at=None,
        ),
        discovered_from=SEED_PAPER_ID,
        added_by=None,
        created_at=STUB_T3,
        updated_at=STUB_T3,
    )
    depth2 = PaperDetail(
        id=DEPTH2_PAPER_ID,
        title="Benchmarking Graph Neural Networks",
        abstract=None,
        authors=[AuthorOut(id=UUID("b0b0b0b0-0000-4000-8000-000000000007"), name="Vijay Pande")],
        year=2020,
        venue="ICLR",
        publication_date=None,
        ids=ExternalIds(doi="10.48550/arxiv.2003.00982", arxiv_id="2003.00982"),
        citation_key=None,
        is_seed=False,
        min_depth=2,
        status=PaperStatus.PDF_SEARCH,
        pdf_status=PdfStatus.SEARCHING,
        field_sources={"title": SourceName.S2, "venue": SourceName.ARXIV},
        artifacts=[_landing("https://arxiv.org/abs/2003.00982", SourceName.ARXIV)],
        queue=PaperQueueStatus(
            item_id=RUNNING_ITEM_ID,
            kind=QueueItemKind.PROCESS,
            state=QueueItemState.RUNNING,
            current_step="pdf_search",
            priority=40,
            depth=2,
            position=None,
            attempts=1,
            last_error=None,
            enqueued_at=STUB_T3,
            started_at=STUB_T4,
        ),
        discovered_from=REFERENCE_PAPER_ID,
        added_by=None,
        created_at=STUB_T3,
        updated_at=STUB_T4,
    )
    next_paper = PaperDetail(
        id=NEXT_PAPER_ID,
        title="A Survey of Self-Supervised Learning for Graphs",
        abstract=None,
        authors=[
            AuthorOut(id=UUID("b0b0b0b0-0000-4000-8000-000000000008"), name="Petar Veličković")
        ],
        year=2023,
        venue=None,
        publication_date=None,
        ids=ExternalIds(),
        citation_key=None,
        is_seed=False,
        min_depth=2,
        status=PaperStatus.QUEUED,
        pdf_status=PdfStatus.UNKNOWN,
        field_sources={"title": SourceName.S2},
        artifacts=[],
        queue=PaperQueueStatus(
            item_id=NEXT_ITEM_ID,
            kind=QueueItemKind.PROCESS,
            state=QueueItemState.QUEUED,
            current_step=None,
            priority=30,
            depth=2,
            position=2,
            attempts=0,
            last_error=None,
            enqueued_at=STUB_T4,
            started_at=None,
        ),
        discovered_from=REFERENCE_PAPER_ID,
        added_by=None,
        created_at=STUB_T4,
        updated_at=STUB_T4,
    )
    return [seed, reference, stub, depth2, next_paper]


def example_paper(paper_id: UUID) -> PaperDetail | None:
    for paper in example_papers():
        if paper.id == paper_id:
            return paper
    return None


# Canned citation edges as (citing_id, cited_id, kind, raw_reference, sources, contexts).
_CITATION_EDGES: list[
    tuple[UUID, UUID | None, CitationTargetKind, str | None, list[SourceName], list[str]]
] = [
    (
        SEED_PAPER_ID,
        REFERENCE_PAPER_ID,
        CitationTargetKind.LIBRARY,
        None,
        [SourceName.S2, SourceName.CROSSREF],
        ["We build on the residual learning framework of He et al. (2016)."],
    ),
    (
        SEED_PAPER_ID,
        STUB_PAPER_ID,
        CitationTargetKind.STUB,
        "Chen X, et al. Graph Representation Learning with Transformers. 2021.",
        [SourceName.S2],
        [],
    ),
    (
        SEED_PAPER_ID,
        None,
        CitationTargetKind.UNRESOLVED,
        "Doe J. A Study of Example Networks. Journal of Examples 42(3), 2019.",
        [SourceName.CROSSREF],
        [],
    ),
    (
        REFERENCE_PAPER_ID,
        DEPTH2_PAPER_ID,
        CitationTargetKind.LIBRARY,
        None,
        [SourceName.S2],
        ["We benchmark against the ResNet baselines of He et al."],
    ),
    (
        DEPTH2_PAPER_ID,
        SEED_PAPER_ID,
        CitationTargetKind.LIBRARY,
        None,
        [SourceName.S2],
        ["Following the Transformer of Vaswani et al., we encode graphs with attention."],
    ),
]


def example_citations(paper_id: UUID, direction: CitationDirection) -> CitationsResponse:
    """Stub citations: ``direction=out`` are the paper's references, ``in`` its citers."""
    by_id = {paper.id: paper for paper in example_papers()}
    items: list[CitationEdge] = []
    for n, (citing_id, cited_id, kind, raw, sources, contexts) in enumerate(_CITATION_EDGES):
        if direction is CitationDirection.OUT and citing_id != paper_id:
            continue
        if direction is CitationDirection.IN and cited_id != paper_id:
            continue
        citing = by_id.get(citing_id)
        cited = by_id.get(cited_id) if cited_id is not None else None
        if citing is None:
            continue
        items.append(
            CitationEdge(
                id=UUID(int=0xD0D0D0D0_0000_4000_8000_000000000000 + n),
                citing=list_item_of(citing),
                cited=list_item_of(cited) if cited is not None else None,
                kind=kind,
                raw_reference=raw,
                sources=sources,
                contexts=contexts,
            )
        )
    return CitationsResponse(items=items, next_cursor=None)


# ---------------------------------------------------------------------------
# Stub routes (T8a). Bodies return example data; T8b implements them for real.
# ---------------------------------------------------------------------------


@router.post("/papers", response_model=AddPaperResponse)
async def add_paper(body: AddPaperRequest) -> AddPaperResponse:
    """STUB (T8a): pretend the identifier resolved to a new seed paper. T8b parses the
    identifier, dedups, creates the paper and enqueues it."""
    seed = example_paper(SEED_PAPER_ID)
    assert seed is not None
    return AddPaperResponse(paper=seed, created=True)


@router.get("/papers", response_model=PaperListResponse)
async def list_papers(
    status: Annotated[PaperStatus | None, Query()] = None,
    pdf_status: Annotated[PdfStatus | None, Query()] = None,
    is_seed: Annotated[bool | None, Query()] = None,
    year_from: Annotated[int | None, Query(ge=1000, le=3000)] = None,
    year_to: Annotated[int | None, Query(ge=1000, le=3000)] = None,
    q: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    cursor: Annotated[
        str | None, Query(description="Opaque cursor from a previous response.")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> PaperListResponse:
    """STUB (T8a): the example library, with the filters applied in memory. T8b queries Postgres
    (ILIKE title search, cursor pagination)."""
    papers = sorted(example_papers(), key=lambda p: p.created_at, reverse=True)
    if status is not None:
        papers = [p for p in papers if p.status is status]
    if pdf_status is not None:
        papers = [p for p in papers if p.pdf_status is pdf_status]
    if is_seed is not None:
        papers = [p for p in papers if p.is_seed is is_seed]
    if year_from is not None:
        papers = [p for p in papers if p.year is not None and p.year >= year_from]
    if year_to is not None:
        papers = [p for p in papers if p.year is not None and p.year <= year_to]
    if q is not None:
        needle = q.casefold()
        papers = [p for p in papers if p.title is not None and needle in p.title.casefold()]
    try:
        offset = int(cursor) if cursor is not None else 0
    except ValueError:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail="invalid cursor"
        ) from None
    if offset < 0:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail="invalid cursor"
        )
    page = papers[offset : offset + limit]
    next_cursor = str(offset + limit) if offset + limit < len(papers) else None
    return PaperListResponse(items=[list_item_of(p) for p in page], next_cursor=next_cursor)


@router.get("/papers/{paper_id}", response_model=PaperDetail)
async def get_paper(paper_id: UUID) -> PaperDetail:
    """STUB (T8a): the example paper, 404 for unknown ids. T8b reads the row plus authors,
    artifacts and live queue status."""
    paper = example_paper(paper_id)
    if paper is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    return paper


@router.get("/papers/{paper_id}/citations", response_model=CitationsResponse)
async def list_citations(
    paper_id: UUID,
    direction: Annotated[CitationDirection, Query()] = CitationDirection.OUT,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 200,
) -> CitationsResponse:
    """STUB (T8a): canned edges for the example papers. T8b queries ``citations`` joined with
    ``papers``; unresolved references come back as ``raw_reference``."""
    if example_paper(paper_id) is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    response = example_citations(paper_id, direction)
    if cursor is not None:
        try:
            offset = int(cursor)
        except ValueError:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail="invalid cursor"
            ) from None
        response = CitationsResponse(
            items=response.items[offset : offset + limit],
            next_cursor=str(offset + limit) if offset + limit < len(response.items) else None,
        )
    return response


@router.post("/papers/{paper_id}/pdf", response_model=PdfUploadResponse)
async def upload_pdf(paper_id: UUID, file: Annotated[UploadFile, File()]) -> PdfUploadResponse:
    """STUB (T8a): pretend the upload succeeded and the paper resumed. T8b stores the file via
    the blob store (T5), attaches a ``pdf`` artifact and enqueues ``resume_after_pdf``."""
    paper = example_paper(paper_id)
    if paper is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    data = await file.read()
    sha = sha256_hex(data)
    artifact = ArtifactOut(
        id=UUID("c0c0c0c0-0000-4000-8000-000000000003"),
        kind=ArtifactKind.PDF,
        storage_key=content_key("pdf", sha, "pdf"),
        sha256=sha,
        mime=file.content_type or "application/pdf",
        source=SourceName.UPLOAD,
        label=file.filename,
    )
    updated = paper.model_copy(
        update={"pdf_status": PdfStatus.UPLOADED, "artifacts": [*paper.artifacts, artifact]}
    )
    return PdfUploadResponse(paper=updated, artifact=artifact)
