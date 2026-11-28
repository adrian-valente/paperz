"""Papers and citations API (design §11). Owned by T8a/T8b (planning/2026-11-26-sprint.md).

T8b implements the T8a contract for real: every route requires auth (``CurrentUser``; CSRF is
enforced inside ``current_user``), reads/writes Postgres through the request session, and
**commits in the route** for mutations (so the ``paperz_events`` NOTIFY payloads of the enqueue
and queue-service changes are delivered on commit). Paths, request/response models and status
codes are the contract.

``POST /papers`` never makes a synchronous external call (design §6.1): a known identifier is
deduplicated with T4b's ``find_existing`` and created race-safely through ``upsert_paper`` with a
minimal ``SourcePaper`` (source ``human``); an unresolved publisher URL becomes a placeholder
paper whose ``landing_url`` artifact T7's resolve step resolves in the worker. Either way the
paper becomes a seed at depth 0, an ``exploration_runs`` row is created and the paper is
enqueued at ``Priority.USER_ADDED``.
"""

from datetime import UTC, date, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi import status as http_status
from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.api.files import get_blob_store
from paperz.auth.deps import CurrentUser
from paperz.contracts.blobstore import BlobStore
from paperz.contracts.domain import (
    ArtifactKind,
    ClassificationSource,
    ExplorationRunState,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SectionKind,
    SourceName,
)
from paperz.contracts.pipeline import Priority
from paperz.contracts.sources import ExternalIds, SourcePaper, UnresolvedUrl
from paperz.core.db import get_session
from paperz.models.papers import Artifact, Citation, Paper
from paperz.models.queue import ExplorationRun, QueueItem
from paperz.pipeline import pdf_fetch
from paperz.pipeline.dedup import ID_COLUMNS, find_existing
from paperz.pipeline.identifiers import InvalidIdentifier, parse_identifier
from paperz.pipeline.max_depth import exploration_max_depth
from paperz.pipeline.pdf_fetch import InvalidPdfError, PaperNotFound, attach_uploaded_pdf
from paperz.pipeline.upsert import (
    identifier_lock_key,
    landing_url_lock_key,
    normalize_url,
    paper_by_landing_url,
    upsert_paper,
)
from paperz.queue.enqueue import PgEnqueuer
from paperz.queue.service import (
    OPEN_STATES,
    authors_by_paper,
    citing_counts,
    list_item,
    position_of,
)
from paperz.schemas.analysis import (
    AnalysisStatus,
    PaperClassificationOut,
    ReprocessRequest,
    SectionOut,
    SummaryFieldOut,
    SummaryOut,
    TypeRef,
    TypeSuggestion,
)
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
    PaperPatchRequest,
    PaperQueueStatus,
    PdfUploadResponse,
)

router = APIRouter(tags=["papers"])


def _parse_cursor(cursor: str | None) -> int:
    """The list endpoints use an opaque offset cursor (the T8a contract); invalid -> 422."""
    if cursor is None:
        return 0
    try:
        offset = int(cursor)
    except ValueError:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail="invalid cursor"
        ) from None
    if offset < 0:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail="invalid cursor"
        )
    return offset


def _escape_like(value: str) -> str:
    """Escape ILIKE wildcards so ``q`` matches literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _artifact_out(artifact: Artifact) -> ArtifactOut:
    return ArtifactOut(
        id=artifact.id,
        kind=artifact.kind,
        url=artifact.url,
        storage_key=artifact.storage_key,
        sha256=artifact.sha256,
        mime=artifact.mime,
        source=artifact.source if artifact.source is not None else SourceName.HUMAN,
        label=artifact.label,
    )


def _contexts(raw: Any) -> list[str]:
    """``citations.contexts`` is jsonb (design §4.3); the API exposes the plain sentences."""
    if isinstance(raw, list):
        return [str(item) for item in raw]
    return []


def _source_names(raw: list[str] | None) -> list[SourceName]:
    names: list[SourceName] = []
    for value in raw or []:
        try:
            names.append(SourceName(value))
        except ValueError:
            continue  # unknown source label in old rows: skip rather than fail the response
    return names


async def _max_depth(session: AsyncSession) -> int:
    """``exploration.max_depth`` from the runtime ``settings`` table (design §4.6; the shared
    reader in :mod:`paperz.pipeline.max_depth` owns the fallback)."""
    return await exploration_max_depth(session)


async def _advisory_lock(session: AsyncSession, key: str) -> None:
    """Take a transaction-scoped advisory lock (released at commit/rollback). The keys are the
    same ones ``upsert_paper`` takes, so a route lock and the upsert's lock compose re-entrantly
    in one transaction and serialize concurrent adds of the same paper across requests."""
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key})


async def _existing_by_landing_url(session: AsyncSession, url: str) -> Paper | None:
    """The paper that already carries ``url`` as a landing artifact (dedup for publisher URLs,
    which carry no identifier until T7's resolve step fetches the page). The URL is normalized
    first, so equivalent spellings (case, default port, trailing slash, fragment) match."""
    return await paper_by_landing_url(session, url)


async def _active_run_for_seed(session: AsyncSession, paper_id: UUID) -> ExplorationRun | None:
    """The seed's currently ``active`` exploration run, if any (reused on re-add instead of
    creating a new one). Callers hold the paper's advisory lock, so concurrent adds of the same
    seed serialize and yield one active run."""
    return (
        (
            await session.execute(
                select(ExplorationRun)
                .where(
                    ExplorationRun.seed_paper_id == paper_id,
                    ExplorationRun.state == ExplorationRunState.ACTIVE,
                )
                .order_by(ExplorationRun.started_at.desc(), ExplorationRun.id.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )


async def _queue_status(session: AsyncSession, paper: Paper) -> PaperQueueStatus | None:
    """The paper's non-terminal queue item as a ``PaperQueueStatus`` (None when idle)."""
    item = (
        await session.execute(
            select(QueueItem).where(
                QueueItem.paper_id == paper.id, QueueItem.state.in_(OPEN_STATES)
            )
        )
    ).scalar_one_or_none()
    if item is None:
        return None
    position = await position_of(session, item) if item.state == QueueItemState.QUEUED else None
    return PaperQueueStatus(
        item_id=item.id,
        kind=item.kind,
        state=item.state,
        current_step=item.current_step.value if item.current_step is not None else None,
        priority=item.priority,
        depth=item.depth,
        position=position,
        attempts=item.attempts,
        last_error=item.last_error,
        enqueued_at=item.enqueued_at,
        started_at=item.started_at,
    )


async def _detail(session: AsyncSession, paper: Paper) -> PaperDetail:
    """The full paper page: authors, artifacts, live queue status, provenance."""
    authors = await authors_by_paper(session, [paper.id])
    artifacts = (
        (
            await session.execute(
                select(Artifact)
                .where(Artifact.paper_id == paper.id)
                .order_by(Artifact.created_at, Artifact.id)
            )
        )
        .scalars()
        .all()
    )
    author_outs = [
        AuthorOut(id=a.id, name=a.name, s2_author_id=a.s2_author_id, orcid=a.orcid)
        for a in authors.get(paper.id, [])
    ]
    artifacts_out = [_artifact_out(a) for a in artifacts]
    artifacts_by_kind: dict[ArtifactKind, list[ArtifactOut]] = {}
    for artifact_out in artifacts_out:
        artifacts_by_kind.setdefault(artifact_out.kind, []).append(artifact_out)
    return PaperDetail(
        id=paper.id,
        title=paper.title,
        abstract=paper.abstract,
        authors=author_outs,
        year=paper.year,
        venue=paper.venue,
        publication_date=paper.publication_date,
        ids=ExternalIds(
            doi=paper.doi,
            arxiv_id=paper.arxiv_id,
            s2_id=paper.s2_id,
            pmid=paper.pmid,
            pmcid=paper.pmcid,
        ),
        citation_key=paper.citation_key,
        is_seed=paper.is_seed,
        min_depth=paper.min_depth,
        status=paper.status,
        pdf_status=paper.pdf_status,
        field_sources=paper.field_sources or {},
        artifacts=artifacts_out,
        artifacts_by_kind=artifacts_by_kind,
        # Sprint-2 analysis fields (T19 contract): classification/summary/sections/analysis_status
        # stay at their defaults here; T22 fills them from the sprint-2 tables.
        queue=await _queue_status(session, paper),
        discovered_from=paper.discovered_from,
        added_by=paper.added_by,
        created_at=paper.created_at,
        updated_at=paper.updated_at,
    )


@router.post("/papers", response_model=AddPaperResponse)
async def add_paper(
    body: AddPaperRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AddPaperResponse:
    """Add a paper by any pasted identifier or URL (design §6.1).

    No synchronous external calls: a known identifier is deduplicated (T4b) and created through
    ``upsert_paper`` with a minimal ``human`` record; an unresolved publisher URL becomes a
    placeholder paper with a normalized ``landing_url`` artifact that T7's resolve step
    resolves in the worker. The paper becomes a seed at depth 0, reuses its active exploration
    run (creating one only when none is active) and is enqueued at ``Priority.USER_ADDED``.
    Concurrent adds of the same identifier/URL serialize on a transaction-scoped advisory lock
    taken before the lookup, so they yield one paper, one open queue item and one active run.
    """
    try:
        parsed = parse_identifier(body.identifier)
    except InvalidIdentifier as exc:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from None

    created = False
    if isinstance(parsed, UnresolvedUrl):
        # Publisher URL: normalize it (case/default port/trailing slash/fragment) and take the
        # landing-URL advisory lock *before* looking the URL up, so two concurrent adds of the
        # same URL serialize (the lock is held until this transaction commits; ``upsert_paper``
        # re-takes the same key re-entrantly and re-checks under it). The normalized URL is what
        # gets stored as the landing artifact.
        url = normalize_url(parsed.url)
        await _advisory_lock(session, landing_url_lock_key(url))
        paper = await _existing_by_landing_url(session, url)
        if paper is None:
            result = await upsert_paper(
                session,
                SourcePaper(source=SourceName.HUMAN, ids=ExternalIds(), landing_url=url),
                is_seed=True,
                min_depth=0,
                added_by=user.id,
            )
            paper, created = result.paper, result.created
    else:
        # Known identifier: lock on it before the lookup, so concurrent adds of the same
        # identifier (and the exploration-run reuse below) serialize on one key.
        await _advisory_lock(session, identifier_lock_key(parsed.kind, parsed.value))
        existing = await find_existing(session, parsed)
        if existing is not None:
            paper = existing
        else:
            ids = ExternalIds(**{ID_COLUMNS[parsed.kind]: parsed.value})
            result = await upsert_paper(
                session,
                SourcePaper(source=SourceName.HUMAN, ids=ids),
                is_seed=True,
                min_depth=0,
                added_by=user.id,
            )
            paper, created = result.paper, result.created

    if not created:
        # Re-add of a paper already in the library: make it a seed at depth 0 (never demotes).
        paper.is_seed = True
        paper.min_depth = 0
        if paper.added_by is None:
            paper.added_by = user.id

    # Reuse the seed's active exploration run when there is one (a re-add of an already-active
    # seed must not spawn a second run); only create a new run when none is active. The paper's
    # advisory lock is still held, so concurrent adds yield exactly one active run.
    run = await _active_run_for_seed(session, paper.id)
    if run is None:
        run = ExplorationRun(seed_paper_id=paper.id, max_depth=await _max_depth(session))
        session.add(run)
        await session.flush()
    await PgEnqueuer(session)(
        paper_id=paper.id,
        kind=QueueItemKind.PROCESS,
        priority=Priority.USER_ADDED,
        depth=0,
        exploration_run_id=run.id,
        enqueued_by=user.id,
    )
    # The enqueuer's raw ``UPDATE papers`` expires the ORM instance; refresh it, then build the
    # response before committing (a commit may expire objects again).
    await session.refresh(paper)
    detail = await _detail(session, paper)
    await session.commit()
    return AddPaperResponse(paper=detail, created=created)


@router.get("/papers", response_model=PaperListResponse)
async def list_papers(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    status: Annotated[PaperStatus | None, Query()] = None,
    pdf_status: Annotated[PdfStatus | None, Query()] = None,
    is_seed: Annotated[bool | None, Query()] = None,
    year_from: Annotated[int | None, Query(ge=1000, le=3000)] = None,
    year_to: Annotated[int | None, Query(ge=1000, le=3000)] = None,
    q: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    show_unexplored: Annotated[
        bool,
        Query(
            description=(
                "Also return the unexplored reference stubs: papers discovered beyond the "
                "current exploration.max_depth that have never been processed (no queue item, "
                "status queued — the `unexplored` bucket of the exploration-run counts). "
                "Default false: they are hidden."
            )
        ),
    ] = False,
    cursor: Annotated[
        str | None, Query(description="Opaque cursor from a previous response.")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> PaperListResponse:
    """The library list: all filters, ILIKE title search and cursor (offset) pagination.

    By default the unexplored stubs (beyond max depth, never processed) are hidden; pass
    ``show_unexplored=true`` to include them (the library's "Show unexplored references" toggle).
    """
    offset = _parse_cursor(cursor)
    stmt = select(Paper)
    if status is not None:
        stmt = stmt.where(Paper.status == status)
    if pdf_status is not None:
        stmt = stmt.where(Paper.pdf_status == pdf_status)
    if is_seed is not None:
        stmt = stmt.where(Paper.is_seed == is_seed)
    if year_from is not None:
        stmt = stmt.where(Paper.year >= year_from)
    if year_to is not None:
        stmt = stmt.where(Paper.year <= year_to)
    if q is not None:
        stmt = stmt.where(Paper.title.ilike(f"%{_escape_like(q)}%", escape="\\"))
    if not show_unexplored:
        # Hide the unexplored stubs (T26): papers beyond the current max depth that were never
        # processed — no queue item ever existed for them and their status is still `queued`.
        # Mirrors the `unexplored` bucket of `pipeline.run_counts.compute_run_counts`.
        max_depth = await exploration_max_depth(session)
        has_item = select(QueueItem.id).where(QueueItem.paper_id == Paper.id).exists()
        stmt = stmt.where(
            or_(
                Paper.min_depth <= max_depth,
                Paper.status != PaperStatus.QUEUED,
                has_item,
            )
        )
    stmt = stmt.order_by(Paper.created_at.desc(), Paper.id.desc()).offset(offset).limit(limit + 1)
    papers = (await session.execute(stmt)).scalars().all()
    has_more = len(papers) > limit
    page = papers[:limit]
    authors = await authors_by_paper(session, [p.id for p in page])
    counts = await citing_counts(session, [p.id for p in page])
    items = [list_item(p, authors.get(p.id, []), citing_count=counts.get(p.id, 0)) for p in page]
    return PaperListResponse(items=items, next_cursor=str(offset + limit) if has_more else None)


@router.get("/papers/{paper_id}", response_model=PaperDetail)
async def get_paper(
    paper_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaperDetail:
    """One paper with artifacts, field provenance and live queue status; 404 when unknown."""
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    return await _detail(session, paper)


@router.get("/papers/{paper_id}/citations", response_model=CitationsResponse)
async def list_citations(
    paper_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    direction: Annotated[CitationDirection, Query()] = CitationDirection.OUT,
    types: Annotated[
        list[str] | None,
        Query(
            description="Sprint 2 (T19 contract): only edges classified with these "
            "citation-type keys, e.g. ?types=uses_method&types=builds_on. T22 implements the "
            "filter; until then the parameter is accepted and ignored."
        ),
    ] = None,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 200,
) -> CitationsResponse:
    """``direction=out``: the paper's references; ``direction=in``: the in-library papers that
    cite it. Resolved targets come back as ``library`` (processed) or ``stub`` (still queued,
    reference-only metadata); unresolvable references carry only ``raw_reference``."""
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    offset = _parse_cursor(cursor)
    stmt = select(Citation)
    if direction is CitationDirection.OUT:
        stmt = stmt.where(Citation.citing_id == paper_id)
    else:
        stmt = stmt.where(Citation.cited_id == paper_id)
    stmt = (
        stmt.order_by(Citation.created_at.asc(), Citation.id.asc()).offset(offset).limit(limit + 1)
    )
    rows = (await session.execute(stmt)).scalars().all()
    has_more = len(rows) > limit
    page = rows[:limit]

    paper_ids = {paper_id}
    for row in page:
        paper_ids.add(row.citing_id)
        if row.cited_id is not None:
            paper_ids.add(row.cited_id)
    papers = (await session.execute(select(Paper).where(Paper.id.in_(paper_ids)))).scalars().all()
    by_id = {p.id: p for p in papers}
    authors = await authors_by_paper(session, list(paper_ids))
    counts = await citing_counts(session, list(paper_ids))

    def item_of(paper: Paper) -> PaperListItem:
        return list_item(paper, authors.get(paper.id, []), citing_count=counts.get(paper.id, 0))

    items: list[CitationEdge] = []
    for row in page:
        citing = by_id[row.citing_id]
        cited = by_id.get(row.cited_id) if row.cited_id is not None else None
        if cited is None:
            kind = CitationTargetKind.UNRESOLVED
        elif cited.status == PaperStatus.QUEUED:
            # Not processed yet: only reference-list metadata (title/IDs), no artifacts.
            kind = CitationTargetKind.STUB
        else:
            kind = CitationTargetKind.LIBRARY
        items.append(
            CitationEdge(
                id=row.id,
                citing=item_of(citing),
                cited=item_of(cited) if cited is not None else None,
                kind=kind,
                raw_reference=row.raw_reference,
                sources=_source_names(row.sources),
                contexts=_contexts(row.contexts),
            )
        )
    return CitationsResponse(items=items, next_cursor=str(offset + limit) if has_more else None)


#: Upload read chunk size (design §6.3 caps a PDF at 100 MB; the route never buffers more than
#: the cap plus one chunk).
UPLOAD_CHUNK_BYTES = 64 * 1024


async def _read_upload_capped(file: UploadFile, max_bytes: int) -> bytes:
    """Stream the uploaded body in chunks, rejecting with 422 as soon as it exceeds
    ``max_bytes`` — the body is never buffered unboundedly in memory."""
    buf = bytearray()
    while True:
        chunk = await file.read(UPLOAD_CHUNK_BYTES)
        if not chunk:
            break
        buf += chunk
        if len(buf) > max_bytes:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"PDF larger than the {max_bytes} byte cap",
            )
    return bytes(buf)


@router.post("/papers/{paper_id}/pdf", response_model=PdfUploadResponse)
async def upload_pdf(
    paper_id: UUID,
    file: Annotated[UploadFile, File()],
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    store: Annotated[BlobStore, Depends(get_blob_store)],
) -> PdfUploadResponse:
    """Attach a user-uploaded PDF (T5's ``attach_uploaded_pdf``) and enqueue
    ``resume_after_pdf`` at ``Priority.RESUME_AFTER_PDF`` — the enqueuer reuses the parked item
    of a ``needs_pdf`` paper. The body is streamed in chunks and rejected with 422 as soon as it
    exceeds the PDF size cap. 404 for an unknown paper, 422 for bytes that are not a PDF."""
    # Read at call time so tests can shrink the cap via monkeypatching.
    data = await _read_upload_capped(file, pdf_fetch.MAX_PDF_BYTES)
    try:
        artifact = await attach_uploaded_pdf(
            session,
            paper_id,
            data,
            file.filename or "upload.pdf",
            store=store,
            content_type=file.content_type,
        )
    except PaperNotFound:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found"
        ) from None
    except InvalidPdfError as exc:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from None
    paper = (await session.execute(select(Paper).where(Paper.id == paper_id))).scalar_one()
    await PgEnqueuer(session)(
        paper_id=paper.id,
        kind=QueueItemKind.RESUME_AFTER_PDF,
        priority=Priority.RESUME_AFTER_PDF,
        depth=paper.min_depth,
        exploration_run_id=None,
        enqueued_by=user.id,
    )
    # The enqueuer's raw ``UPDATE papers`` expires the ORM instance; refresh it, then build the
    # response before committing (a commit may expire objects again).
    await session.refresh(paper)
    response = PdfUploadResponse(
        paper=await _detail(session, paper), artifact=_artifact_out(artifact)
    )
    await session.commit()
    return response


# ---------------------------------------------------------------------------
# Sprint 2 stubs (T19 contract; T22 implements the real routes)
# ---------------------------------------------------------------------------
#
# Like the T8a stubs, these return fixed, schema-valid example data and never touch the
# database, so the frontend (T23) can be built against the contract now. T22 replaces the
# handler bodies; paths, request/response models and status codes are the contract. The stubs
# answer any paper id with the example (T22 returns 404 for unknown papers).

S2_STUB_AUTHOR_ID = UUID("b0b0b0b0-1111-4111-8111-111111111111")
S2_STUB_ARTIFACT_BASE = UUID("c0c0c0c0-1111-4111-8111-111111111110")
S2_STUB_T0 = datetime(2026, 11, 20, 9, 30, 0, tzinfo=UTC)
S2_STUB_T1 = datetime(2026, 11, 28, 16, 45, 0, tzinfo=UTC)
S2_STUB_REPROCESS_ITEM_ID = UUID("77777777-1111-4111-8111-111111111111")


def _s2_example_detail(paper_id: UUID, *, human_override: bool) -> PaperDetail:
    """The example paper detail the sprint-2 stubs return: a fully analyzed paper (method),
    with a human type override when ``human_override`` (then the LLM answer shows as
    ``llm_suggestion``)."""
    landing = ArtifactOut(
        id=UUID(int=S2_STUB_ARTIFACT_BASE.int + 1),
        kind=ArtifactKind.LANDING_URL,
        url="https://arxiv.org/abs/1706.03762",
        source=SourceName.ARXIV,
    )
    pdf = ArtifactOut(
        id=UUID(int=S2_STUB_ARTIFACT_BASE.int + 2),
        kind=ArtifactKind.PDF,
        storage_key="pdf/9f/86/d0/9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00.pdf",
        sha256="9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        mime="application/pdf",
        source=SourceName.UNPAYWALL,
        label="Publisher PDF",
    )
    dataset = ArtifactOut(
        id=UUID(int=S2_STUB_ARTIFACT_BASE.int + 3),
        kind=ArtifactKind.DATASET,
        url="https://doi.org/10.5281/zenodo.1234567",
        source=SourceName.LLM_EXTRACTED,
        label="WikiText-103 preprocessed (Zenodo)",
    )
    code = ArtifactOut(
        id=UUID(int=S2_STUB_ARTIFACT_BASE.int + 4),
        kind=ArtifactKind.CODE,
        url="https://github.com/example/attention",
        source=SourceName.REGEX_EXTRACTED,
        label="Reference implementation",
    )
    artifacts = [landing, pdf, dataset, code]
    by_kind: dict[ArtifactKind, list[ArtifactOut]] = {}
    for artifact in artifacts:
        by_kind.setdefault(artifact.kind, []).append(artifact)
    classification = PaperClassificationOut(
        primary=TypeRef(key="method", name="Method / tool / algorithm"),
        secondary=[TypeRef(key="observation", name="Observation / new data")],
        confidence=0.8,
        rationale="The paper proposes a new architecture and evaluates it on translation "
        "benchmarks.",
        source=ClassificationSource.HUMAN if human_override else ClassificationSource.LLM,
        stale=False,
        llm_suggestion=TypeSuggestion(
            primary=TypeRef(key="observation", name="Observation / new data"),
            secondary=[],
        )
        if human_override
        else None,
        model="mistral/mistral-large-4",
        prompt_version=1,
        updated_at=S2_STUB_T1,
    )
    summary = SummaryOut(
        type_key="method",
        type_version=1,
        fields=[
            SummaryFieldOut(
                key="problem",
                label="Problem",
                description="What problem the method solves.",
                type="string",
                value="Sequential computation in RNNs limits parallelization and long-range "
                "dependencies.",
            ),
            SummaryFieldOut(
                key="key_idea",
                label="Key idea",
                type="string",
                value="Replace recurrence with multi-head self-attention.",
            ),
            SummaryFieldOut(
                key="evaluation",
                label="Evaluation",
                description="Datasets, baselines, metrics.",
                type="object",
                value="WMT 2014 English-German: 28.4 BLEU (+2.0 over prior best); "
                "English-French: 41.0 BLEU.",
            ),
            SummaryFieldOut(
                key="code_availability",
                label="Code availability",
                type="string",
                value="Reference implementation linked in the paper.",
            ),
        ],
        tldr="The Transformer replaces recurrence with self-attention, training faster and "
        "reaching state-of-the-art BLEU on WMT 2014 translation.",
        contributions=[
            "First sequence model based entirely on attention",
            "28.4 BLEU on WMT 2014 En-De, +2.0 over the previous best",
        ],
        model="mistral/mistral-large-4",
        prompt_version=1,
        version=1,
        stale=False,
        created_at=S2_STUB_T1,
    )
    sections = [
        SectionOut(
            ordinal=0, kind=SectionKind.ABSTRACT, heading="Abstract", page_from=1, page_to=1
        ),
        SectionOut(
            ordinal=1, kind=SectionKind.INTRO, heading="1 Introduction", page_from=1, page_to=3
        ),
        SectionOut(
            ordinal=2,
            kind=SectionKind.METHODS,
            heading="3 Model Architecture",
            page_from=3,
            page_to=7,
        ),
        SectionOut(
            ordinal=3,
            kind=SectionKind.RESULTS,
            heading="5.1 Machine translation",
            page_from=7,
            page_to=9,
        ),
        SectionOut(
            ordinal=4, kind=SectionKind.DISCUSSION, heading="6 Conclusion", page_from=10, page_to=10
        ),
    ]
    return PaperDetail(
        id=paper_id,
        title="Attention Is All You Need",
        abstract="The dominant sequence transduction models are based on complex recurrent or "
        "convolutional neural networks...",
        authors=[AuthorOut(id=S2_STUB_AUTHOR_ID, name="Ashish Vaswani", s2_author_id="1741101")],
        year=2017,
        venue="NeurIPS",
        publication_date=date(2017, 12, 6),
        ids=ExternalIds(doi="10.48550/arxiv.1706.03762", arxiv_id="1706.03762"),
        citation_key="vaswani2017attention",
        is_seed=True,
        min_depth=0,
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
        field_sources={
            "title": SourceName.S2,
            "abstract": SourceName.S2,
            "venue": SourceName.CROSSREF,
        },
        artifacts=artifacts,
        artifacts_by_kind=by_kind,
        classification=classification,
        summary=summary,
        sections=sections,
        analysis_status=AnalysisStatus.DONE,
        queue=None,
        discovered_from=None,
        added_by=None,
        created_at=S2_STUB_T0,
        updated_at=S2_STUB_T1,
    )


@router.patch("/papers/{paper_id}", response_model=PaperDetail)
async def patch_paper(
    paper_id: UUID,
    body: PaperPatchRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaperDetail:
    """Human overrides on a paper (design §11). Sprint 2: the paper-type override — T22 writes
    a ``paper_classifications`` row with ``source = human`` (never overwritten by reprocessing;
    the LLM answer stays visible as ``llm_suggestion``) and returns the updated detail. Setting
    ``primary_type = null`` clears the override. 404 for an unknown paper.

    T19 stub: returns the example detail with the override applied, without touching the
    database.
    """
    return _s2_example_detail(paper_id, human_override=body.primary_type is not None)


@router.post("/papers/{paper_id}/reprocess", response_model=PaperDetail)
async def reprocess_paper(
    paper_id: UUID,
    body: ReprocessRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaperDetail:
    """Re-run pipeline steps for one paper (design §11): T22 enqueues a ``reprocess``
    ``queue_items`` row (priority 80, ``steps`` subset, ``start_step``) and returns the updated
    detail; 404 for an unknown paper, 409 when an open item already exists for it.

    T19 stub: returns the example detail with a running ``reprocess`` queue item.
    """
    detail = _s2_example_detail(paper_id, human_override=False)
    detail.analysis_status = AnalysisStatus.RUNNING
    detail.queue = PaperQueueStatus(
        item_id=S2_STUB_REPROCESS_ITEM_ID,
        kind=QueueItemKind.REPROCESS,
        state=QueueItemState.RUNNING,
        current_step="analyze",
        priority=Priority.MANUAL_REPROCESS,
        depth=detail.min_depth,
        position=None,
        attempts=0,
        last_error=None,
        enqueued_at=S2_STUB_T1,
        started_at=S2_STUB_T1,
    )
    return detail
