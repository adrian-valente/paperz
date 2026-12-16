"""Papers and citations API (design §11).

Every route requires auth (``CurrentUser``; CSRF is enforced inside ``current_user``),
reads/writes Postgres through the request session, and **commits in the route** for mutations
(so the ``paperz_events`` NOTIFY payloads of the enqueue and queue-service changes are delivered
on commit). Paths, request/response models and status codes are the contract.

``POST /papers`` never makes a synchronous external call (design §6.1): a known identifier is
deduplicated with ``find_existing`` and created race-safely through ``upsert_paper`` with a
minimal ``SourcePaper`` (source ``human``); an unresolved publisher URL becomes a placeholder
paper whose ``landing_url`` artifact the resolve step resolves in the worker. Either way the
paper is added to the library and enqueued at ``Priority.USER_ADDED``.
``POST /papers/{id}/library`` ("Add to library") does the same for a paper already in the
database (typically a reference), through the same helper. Only library papers are ever
processed; their references get metadata only, through the ``references`` step.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi import status as http_status
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin import outputs as analysis
from paperz.admin.reprocess import enqueue_reprocess, open_item_exists
from paperz.annotations import service as annotation_service
from paperz.api.files import get_blob_store
from paperz.auth.deps import AdminUser, CurrentUser
from paperz.chat import queries as chat_queries
from paperz.contracts.blobstore import BlobStore
from paperz.contracts.domain import (
    ArtifactKind,
    ClassificationSource,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SourceName,
)
from paperz.contracts.events import PaperDeleted
from paperz.contracts.pipeline import Priority, StepName
from paperz.contracts.sources import ExternalIds, SourcePaper, UnresolvedUrl
from paperz.core.db import get_session
from paperz.labels import service as label_service
from paperz.library import library_predicate, library_search_predicate
from paperz.library.counts import (
    library_counts,
    paper_cited_by_count,
    paper_note_preview,
    paper_reference_counts,
)
from paperz.library.delete import (
    PaperDeleteError,
    delete_library_paper,
    deletion_impact,
)
from paperz.library.sort import (
    InvalidCursor,
    decode_cursor,
    encode_cursor,
    library_order,
    paginate,
)
from paperz.models.analysis import (
    CitationClassification,
    CitationType,
    PaperClassification,
    PaperType,
)
from paperz.models.papers import Artifact, Citation, Paper
from paperz.models.queue import QueueItem
from paperz.notes import service as notes_service
from paperz.notes.service import NotesError
from paperz.pipeline import pdf_fetch, pdf_research
from paperz.pipeline.dedup import ID_COLUMNS, find_existing
from paperz.pipeline.identifiers import InvalidIdentifier, parse_identifier
from paperz.pipeline.pdf_fetch import InvalidPdfError, PaperNotFound, attach_uploaded_pdf
from paperz.pipeline.reference_resolution import parse_raw_reference
from paperz.pipeline.references import display_authors
from paperz.pipeline.upsert import (
    identifier_lock_key,
    landing_url_lock_key,
    normalize_url,
    paper_by_landing_url,
    upsert_paper,
)
from paperz.queue.enqueue import PgEnqueuer
from paperz.queue.events import publish
from paperz.queue.service import (
    OPEN_STATES,
    authors_by_paper,
    list_item,
    position_of,
)
from paperz.references.display import display_title
from paperz.schemas.analysis import ClassificationBasis, ReprocessRequest
from paperz.schemas.papers import (
    AddPaperRequest,
    AddPaperResponse,
    AddToLibraryResponse,
    ArtifactOut,
    AuthorOut,
    CitationDirection,
    CitationEdge,
    CitationsResponse,
    LibraryCounts,
    PaperDeletionImpact,
    PaperDetail,
    PaperListResponse,
    PaperListSort,
    PaperNote,
    PaperNoteUpdate,
    PaperPatchRequest,
    PaperQueueStatus,
    PdfResearchOneResponse,
    PdfResearchRequest,
    PdfResearchResponse,
    PdfUploadResponse,
    ReferenceCounts,
)

router = APIRouter(tags=["papers"])


def _parse_cursor(cursor: str | None) -> int:
    """The citations list uses an opaque offset cursor; invalid -> 422."""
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


def _require_library(paper: Paper) -> None:
    """The write guard (sprint 6, library model): the endpoints that edit or process a paper
    answer 409 ``not_in_library`` on a reference (``in_library = false``)."""
    if not paper.in_library:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT, detail="not_in_library"
        ) from None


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


async def _advisory_lock(session: AsyncSession, key: str) -> None:
    """Take a transaction-scoped advisory lock (released at commit/rollback). The keys are the
    same ones ``upsert_paper`` takes, so a route lock and the upsert's lock compose re-entrantly
    in one transaction and serialize concurrent adds of the same paper across requests."""
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": key})


async def _queue_status(session: AsyncSession, paper: Paper) -> PaperQueueStatus | None:
    """The paper's queue item as a ``PaperQueueStatus``: its open (queued/running/parked) item
    when it has one, else its latest item **when that one failed** (so the paper page can show
    "Failed: <error>" with a retry); ``None`` otherwise. A failure followed by a later run (done
    or cancelled) is history, not the paper's state: it is not reported. A paper has at most one
    open item at a time, so the latest item by ``enqueued_at`` is the latest run. The position is
    computed for queued items only (the same claim filter the dispatcher uses)."""
    item = (
        await session.execute(
            select(QueueItem).where(
                QueueItem.paper_id == paper.id, QueueItem.state.in_(OPEN_STATES)
            )
        )
    ).scalar_one_or_none()
    if item is None:
        latest = (
            await session.execute(
                select(QueueItem)
                .where(QueueItem.paper_id == paper.id)
                .order_by(QueueItem.enqueued_at.desc(), QueueItem.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if latest is not None and latest.state == QueueItemState.FAILED:
            item = latest
    if item is None:
        return None
    position = await position_of(session, item) if item.state == QueueItemState.QUEUED else None
    return PaperQueueStatus(
        item_id=item.id,
        kind=item.kind,
        state=item.state,
        current_step=item.current_step.value if item.current_step is not None else None,
        priority=item.priority,
        position=position,
        attempts=item.attempts,
        last_error=item.last_error,
        enqueued_at=item.enqueued_at,
        started_at=item.started_at,
    )


async def _classification_basis(
    session: AsyncSession, paper_id: UUID
) -> ClassificationBasis | None:
    """The basis of the paper's *effective* classification (human row when overridden, else
    the ``llm`` row), parsed from the row's composite ``prompt_version`` (``...|basis=abstract``
    for a type classified from the title + abstract of a paper without a PDF). ``None`` for
    human overrides — their rows carry no prompt version. The import is lazy because the analyze
    package pulls in litellm, which the API process does not import at startup (the same pattern
    as :func:`paperz.admin.staleness.output_staleness`)."""
    from paperz.pipeline.steps.analyze.currency import basis_of_prompt_version

    rows = (await analysis.classifications_by_paper(session, [paper_id])).get(paper_id, {})
    effective = rows.get(ClassificationSource.HUMAN) or rows.get(ClassificationSource.LLM)
    if effective is None or effective.prompt_version is None:
        return None
    return basis_of_prompt_version(effective.prompt_version)


async def _detail(session: AsyncSession, paper: Paper, user_id: UUID) -> PaperDetail:
    """The full paper page: authors, artifacts (flat and grouped by kind), live queue status,
    provenance, the analysis outputs (effective classification with the LLM suggestion, latest
    summary rendered with the type schema, section outline, analysis status; read by
    :mod:`paperz.admin.outputs`), the reader info (the stored PDF the reader opens), the
    annotation count, and the collapsed-row previews: the reference/cited-by aggregate counts
    and the caller's note preview (aggregate queries in :mod:`paperz.library.counts`, no N+1).

    **Strict for references** (``in_library = false``, sprint 6 library model): the page keeps
    identity, metadata, abstract, identifiers, links (artifacts), ``discovered_from`` and
    ``cited_by_count`` (library citers only), and returns **no analysis outputs** — no
    classification, summary, sections, analysis status/outputs, labels, note preview,
    reference counts, queue, reader or annotation count. The rows exist in the database (from
    before the paper left the library); they are hidden, never deleted."""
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
    if paper.in_library:
        classification = await analysis.classification_out(session, paper.id)
        if classification is not None:
            classification.basis = await _classification_basis(session, paper.id)
        summary = await analysis.summary_out(session, paper.id)
        sections = await analysis.sections_out(session, paper.id)
        analysis_status = await analysis.analysis_status(session, paper)
        analysis_outputs = await analysis.analysis_outputs_out(session, paper.id)
        labels = await label_service.paper_labels_out(session, paper.id)
        queue = await _queue_status(session, paper)
        reader = await annotation_service.reader_info(session, paper.id)
        annotation_count = await annotation_service.annotation_count(session, paper.id)
        reference_counts: ReferenceCounts | None = await paper_reference_counts(session, paper.id)
        note_preview = await paper_note_preview(session, paper.id, user_id)
    else:
        # A reference: strict page — analysis outputs stay hidden.
        classification = None
        summary = None
        sections = []
        analysis_status = None
        analysis_outputs = []
        labels = []
        queue = None
        reader = None
        annotation_count = 0
        reference_counts = None
        note_preview = None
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
        in_library=paper.in_library,
        status=paper.status,
        pdf_status=paper.pdf_status,
        field_sources=paper.field_sources or {},
        artifacts=artifacts_out,
        artifacts_by_kind=artifacts_by_kind,
        classification=classification,
        summary=summary,
        sections=sections,
        analysis_status=analysis_status,
        analysis_outputs=analysis_outputs,
        labels=labels,
        queue=queue,
        discovered_from=paper.discovered_from,
        added_by=paper.added_by,
        created_at=paper.created_at,
        updated_at=paper.updated_at,
        reader=reader,
        annotation_count=annotation_count,
        # The collapsed-row previews: reference/cited-by counts and the caller's own note
        # preview (:mod:`paperz.library.counts`). ``cited_by_count`` counts library citers only,
        # on library and reference pages alike.
        reference_counts=reference_counts,
        cited_by_count=await paper_cited_by_count(session, paper.id),
        note_preview=note_preview,
    )


@router.post("/papers", response_model=AddPaperResponse)
async def add_paper(
    body: AddPaperRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AddPaperResponse:
    """Add a paper by any pasted identifier or URL (design §6.1).

    No synchronous external calls: a known identifier is deduplicated and created through
    ``upsert_paper`` with a minimal ``human`` record; an unresolved publisher URL becomes a
    placeholder paper with a normalized ``landing_url`` artifact that the resolve step
    resolves in the worker. The paper is added to the library (:func:`_add_to_library`) and
    enqueued at ``Priority.USER_ADDED``. Concurrent adds of the same identifier/URL serialize on
    a transaction-scoped advisory lock taken before the lookup, so they yield one paper and one
    open queue item.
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
        paper = await paper_by_landing_url(session, url)
        if paper is None:
            result = await upsert_paper(
                session,
                SourcePaper(source=SourceName.HUMAN, ids=ExternalIds(), landing_url=url),
                in_library=True,
                added_by=user.id,
            )
            paper, created = result.paper, result.created
    else:
        # Known identifier: lock on it before the lookup, so concurrent adds of the same
        # identifier serialize on one key.
        await _advisory_lock(session, identifier_lock_key(parsed.kind, parsed.value))
        existing = await find_existing(session, parsed)
        if existing is not None:
            paper = existing
        else:
            ids = ExternalIds(**{ID_COLUMNS[parsed.kind]: parsed.value})
            result = await upsert_paper(
                session,
                SourcePaper(source=SourceName.HUMAN, ids=ids),
                in_library=True,
                added_by=user.id,
            )
            paper, created = result.paper, result.created

    await _add_to_library(session, paper, user.id)
    # Build the response before committing (a commit may expire objects again).
    detail = await _detail(session, paper, user.id)
    await session.commit()
    return AddPaperResponse(paper=detail, created=created)


async def _add_to_library(session: AsyncSession, paper: Paper, user_id: UUID) -> None:
    """Add ``paper`` to the library — what adding a paper means, shared by ``POST /papers`` and
    ``POST /papers/{id}/library``: ``in_library`` (never demotes), ``added_by`` filled when NULL,
    and a ``process`` item at ``Priority.USER_ADDED`` enqueued by the user. Which steps the item
    runs depends on the paper's status:

    - ``unprocessed`` (a reference never processed), ``queued``, ``failed`` or ``needs_pdf``:
      a full ``process`` (from ``resolve``). For ``needs_pdf`` the paper's progress is reset too,
      so the reactivated parked item re-runs ``pdf_search``.
    - ``ready`` (already analysed, e.g. by the old exploration before the paper left the
      library): a ``process`` item that starts at ``references``, so only the cheap last step
      runs.

    Idempotent: the enqueuer keeps at most one open item per paper, so re-adding a library paper
    never queues a second item.

    The paper's row is locked first (``FOR UPDATE``, reloading its attributes), so concurrent
    calls for the same paper — through either route — serialize. Leaves the instance refreshed
    (the enqueuer's raw ``UPDATE papers`` expires it); never commits."""
    await session.flush()  # the refresh below must not drop pending changes to the paper
    await session.refresh(paper, with_for_update=True)
    paper.in_library = True
    if paper.added_by is None:
        paper.added_by = user_id
    start_step: StepName | None = None
    if paper.status == PaperStatus.UNPROCESSED:
        # The paper was a reference; it now waits for its queue item like any added paper.
        paper.status = PaperStatus.QUEUED
    elif paper.status == PaperStatus.READY:
        # Already analysed: only the references step is worth re-running.
        start_step = StepName.REFERENCES
    elif paper.status == PaperStatus.NEEDS_PDF:
        # The enqueuer reactivates the parked item but keeps the paper's
        # ``last_completed_step``, which would skip ``pdf_search`` — reset the progress so the
        # full process (PDF search included) re-runs.
        await session.execute(
            text("UPDATE papers SET last_completed_step = NULL WHERE id = :paper_id"),
            {"paper_id": paper.id},
        )
    await PgEnqueuer(session)(
        paper_id=paper.id,
        kind=QueueItemKind.PROCESS,
        priority=Priority.USER_ADDED,
        enqueued_by=user_id,
        start_step=start_step,
    )
    await session.refresh(paper)


@router.get("/papers", response_model=PaperListResponse)
async def list_papers(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    status: Annotated[PaperStatus | None, Query()] = None,
    pdf_status: Annotated[PdfStatus | None, Query()] = None,
    year_from: Annotated[int | None, Query(ge=1000, le=3000)] = None,
    year_to: Annotated[int | None, Query(ge=1000, le=3000)] = None,
    q: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=200,
            description=(
                "Free-form search: every term (whitespace-separated, quoted phrases stay "
                "one term, at most 8) must match at least one of the title, an author's name, "
                "the year (4-digit terms) or the name/alias of an effective label — see "
                "paperz.library.query."
            ),
        ),
    ] = None,
    label_id: Annotated[
        UUID | None,
        Query(
            description=(
                "Only papers carrying this label effectively (non-rejected), including papers "
                "labelled with labels merged into it."
            )
        ),
    ] = None,
    type: Annotated[
        str | None,
        Query(
            description=(
                "Only papers whose effective primary type has this key (the human override wins)."
            )
        ),
    ] = None,
    sort: Annotated[
        PaperListSort,
        Query(
            description=(
                "The order — `recent` (newest first, the default), `year_desc` / "
                "`year_asc` (then title; no year last), `title` (A to Z, case- and "
                "accent-insensitive; non-Latin initials after Z, untitled last) or `author` (the "
                "first author's family name, then title; no authors last). Composes with every "
                "filter; see paperz.library.sort."
            )
        ),
    ] = PaperListSort.RECENT,
    cursor: Annotated[
        str | None,
        Query(
            description=(
                "Opaque keyset cursor from a previous response of the same `sort` (another "
                "sort's cursor is a 422)."
            )
        ),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> PaperListResponse:
    """The library list: all filters, the free-form search, the sort and keyset pagination.

    Only **library** papers are listed (``papers.in_library`` — the papers the user added;
    references are reachable through a library paper's references, not here). The ``status`` /
    ``pdf_status`` / year / label / type filters compose with the list (the Needs-PDF
    page uses ``status=needs_pdf``).

    ``q`` is the free-form search (title, author, year, effective label name/alias — every
    term must match one of them; see :mod:`paperz.library.query`).

    The ``label_id`` / ``type`` filters are applied server-side
    (:mod:`paperz.labels.service`), and every row carries its label chips
    (``PaperListItem.labels``).

    ``sort`` picks the order (:mod:`paperz.library.sort`), and the cursor is a
    keyset on that order's keys (ending on the paper id): the next page is the rows strictly
    after the previous page's last row, so a page boundary inside equal years, titles or family
    names never repeats or skips a row, and arrivals between two requests shift nothing."""
    order = library_order(sort)
    try:
        after = None if cursor is None else decode_cursor(cursor, order)
    except InvalidCursor:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail="invalid cursor"
        ) from None
    stmt = select(Paper)
    if status is not None:
        stmt = stmt.where(Paper.status == status)
    if pdf_status is not None:
        stmt = stmt.where(Paper.pdf_status == pdf_status)
    if year_from is not None:
        stmt = stmt.where(Paper.year >= year_from)
    if year_to is not None:
        stmt = stmt.where(Paper.year <= year_to)
    if q is not None:
        # The free-form search predicate (title/author/year/effective-label terms) in one
        # SQL query — :mod:`paperz.library.query`.
        stmt = stmt.where(await library_search_predicate(session, q))
    if label_id is not None:
        stmt = stmt.where(label_service.papers_label_filter(label_id))
    if type is not None:
        stmt = stmt.where(label_service.papers_type_filter(type))
    # The Library lists library papers only (``in_library``) — the same predicate the
    # search's ``scope=library`` applies, so the two can never drift; see
    # :func:`paperz.library.library_predicate`.
    stmt = stmt.where(await library_predicate(session))
    rows = (await session.execute(paginate(stmt, order, after, limit))).all()
    has_more = len(rows) > limit
    page = [row[0] for row in rows[:limit]]
    authors = await authors_by_paper(session, [p.id for p in page])
    # ``citing_count`` counts library citers only (the library predicate), like Cited by.
    counts = await analysis.library_citing_counts(session, [p.id for p in page])
    items = [list_item(p, authors.get(p.id, []), citing_count=counts.get(p.id, 0)) for p in page]
    # The effective primary type of each row, resolved in one batched query (no N+1).
    items = await analysis.attach_primary_types(session, items)
    # The label chips of each row, in one batched query (no N+1).
    items = await label_service.attach_label_chips(session, items)
    next_cursor = encode_cursor(order, tuple(rows[limit - 1][1:])) if has_more else None
    return PaperListResponse(items=items, next_cursor=next_cursor)


@router.get("/papers/counts", response_model=LibraryCounts)
async def get_library_counts(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LibraryCounts:
    """The sidebar's preset counts: library papers (all), ``needs_pdf``, and one count per
    effective label (human overrides, rejected excluded, merged labels counted on their target;
    only labels with at least one paper).

    "Library" is the library predicate (:func:`paperz.library.library_predicate`,
    ``papers.in_library``), the same one ``GET /papers`` applies. Computed as aggregate SQL in
    :mod:`paperz.library.counts` — a handful of queries, no per-label loop. Declared **before**
    ``/papers/{paper_id}`` so "counts" is not parsed as a UUID. Same auth as ``GET /papers``.
    """
    return await library_counts(session)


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
    return await _detail(session, paper, user.id)


@router.post("/papers/{paper_id}/library", response_model=AddToLibraryResponse)
async def add_to_library(
    paper_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AddToLibraryResponse:
    """Add a paper already in the database to the library (the reference page's "Add to
    library"): exactly what ``POST /papers`` does for a paper that exists
    (:func:`_add_to_library`) — ``in_library``, ``added_by`` filled when NULL, and a
    ``process`` item at ``Priority.USER_ADDED``: a full process for a paper that was never
    processed, failed or ``needs_pdf`` (the parked item is reactivated and ``pdf_search``
    re-runs), or one starting at ``references`` for a paper that is already ``ready``.

    Idempotent: on a paper already in the library it answers 200 again without a second open
    item. 404 for an unknown paper. Commits in the route."""
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    await _add_to_library(session, paper, user.id)
    detail = await _detail(session, paper, user.id)
    await session.commit()
    return AddToLibraryResponse(paper=detail)


@router.get("/papers/{paper_id}/citations", response_model=CitationsResponse)
async def list_citations(
    paper_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    direction: Annotated[CitationDirection, Query()] = CitationDirection.OUT,
    types: Annotated[
        list[str] | None,
        Query(
            description="Only edges classified with these "
            "citation-type keys, e.g. ?types=uses_method&types=builds_on (an edge matches when "
            "any of its stored classifications — human or LLM — has one of these keys)."
        ),
    ] = None,
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 200,
) -> CitationsResponse:
    """``direction=out``: the paper's references (all of them, each with its ``in_library``);
    ``direction=in``: the **library** papers that cite it — on library and reference pages
    alike, reference citers are never listed. Resolved targets come back as ``library``
    (in the library) or ``stub`` (a reference); unresolvable references carry only
    ``raw_reference`` plus their structured ``raw_*`` fields (stored on the row, or parsed
    from ``raw_reference`` at read time when the columns are NULL) so the page can show a title
    and a link for them. Raw edges carry their search state: ``kind = web`` for web references
    (non-scholarly link, not a PDF — shown as written, with an Open link, never searched) and
    ``search_pending`` while the background ``reference-search`` job is still looking them up.
    Edges carry their effective citation types (human override wins), the
    LLM suggestion when overridden, and the structured citation contexts."""
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    offset = _parse_cursor(cursor)
    stmt = select(Citation)
    if direction is CitationDirection.OUT:
        stmt = stmt.where(Citation.citing_id == paper_id)
    else:
        # Cited by: library citers only (the library predicate).
        stmt = stmt.where(
            Citation.cited_id == paper_id,
            Citation.citing_id.in_(select(Paper.id).where(await library_predicate(session))),
        )
    if types:
        # An edge matches when any of its classifications (either source) uses one of the keys.
        stmt = stmt.where(
            select(1)
            .select_from(CitationClassification)
            .join(CitationType, CitationType.id == CitationClassification.citation_type_id)
            .where(
                CitationClassification.citation_id == Citation.id,
                CitationType.key.in_(types),
            )
            .exists()
        )
    stmt = (
        stmt.order_by(Citation.created_at.asc(), Citation.id.asc()).offset(offset).limit(limit + 1)
    )
    rows = (await session.execute(stmt)).scalars().all()
    has_more = len(rows) > limit
    page = rows[:limit]
    items = await analysis.edges_out(session, page)
    for row, item in zip(page, items, strict=True):
        _fill_raw_reference_fields(item, row)
    return CitationsResponse(items=items, next_cursor=str(offset + limit) if has_more else None)


def _fill_raw_reference_fields(item: CitationEdge, row: Citation) -> None:
    """Fill the edge's raw-reference fields from the row's ``raw_*`` columns. When the columns
    are NULL (the row predates migration 0014 or was not re-parsed since), compute title / year /
    first author from ``raw_reference`` at read time with the same parser the pipeline uses, so
    the API is consistent for old rows too."""
    item.raw_title = row.raw_title
    item.raw_year = row.raw_year
    item.raw_authors = row.raw_authors
    item.raw_venue = row.raw_venue
    item.raw_url = row.raw_url
    # The server-side display title: what the paper wrote (linked title, else the raw
    # fields above, else authors/year, else the URL's host and path).
    item.display_title = display_title(row, item.cited.title if item.cited is not None else None)
    if row.raw_reference is None:
        return
    if item.raw_title is not None and item.raw_year is not None and item.raw_authors is not None:
        return
    fields = parse_raw_reference(row.raw_reference)
    if item.raw_title is None:
        item.raw_title = fields.title
    if item.raw_year is None:
        item.raw_year = fields.year
    if item.raw_authors is None and fields.first_author is not None:
        item.raw_authors = display_authors([fields.first_author])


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
    """Attach a user-uploaded PDF (``attach_uploaded_pdf``) and enqueue
    ``resume_after_pdf`` at ``Priority.RESUME_AFTER_PDF`` — the enqueuer reuses the parked item
    of a ``needs_pdf`` paper. The body is streamed in chunks and rejected with 422 as soon as it
    exceeds the PDF size cap. 404 for an unknown paper, 409 ``not_in_library`` for a reference
    (nothing is ever processed for one), 422 for bytes that are not a PDF."""
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    _require_library(paper)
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
        enqueued_by=user.id,
    )
    # The enqueuer's raw ``UPDATE papers`` expires the ORM instance; refresh it, then build the
    # response before committing (a commit may expire objects again).
    await session.refresh(paper)
    response = PdfUploadResponse(
        paper=await _detail(session, paper, user.id), artifact=_artifact_out(artifact)
    )
    await session.commit()
    return response


# ---------------------------------------------------------------------------
# Re-search open-access PDFs for needs_pdf papers
# ---------------------------------------------------------------------------


@router.post("/papers/pdf-research", response_model=PdfResearchResponse)
async def pdf_research_all(
    body: PdfResearchRequest,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PdfResearchResponse:
    """Re-search open-access PDFs for **all library** ``needs_pdf`` papers (admin).

    Library-only (sprint 6, library model): references with ``needs_pdf`` status are never
    re-searched — nothing is ever enqueued for a reference. ``estimate_only=true`` (the default)
    only returns how many library ``needs_pdf`` papers a re-search would cover — those that do
    not already have a queued/running item. ``estimate_only=false`` additionally enqueues each
    of them through the normal paper queue at the **lowest** priority (behind every user item,
    one paper at a time in the worker — never in this request), starting at ``pdf_search``: if
    the search finds a PDF, the paper continues through parse and analyze like any found PDF
    (that paid analysis is the cost the user accepts)."""
    eligible = [paper for paper in await pdf_research.needs_pdf_papers(session) if paper.in_library]
    papers = len(eligible)
    enqueued: int | None = None
    if not body.estimate_only:
        enqueued = 0
        for paper in eligible:
            await pdf_research.enqueue_pdf_research(session, paper, enqueued_by=user.id)
            enqueued += 1
        await session.commit()
    return PdfResearchResponse(estimate_only=body.estimate_only, papers=papers, enqueued=enqueued)


@router.post("/papers/{paper_id}/pdf-research", response_model=PdfResearchOneResponse)
async def pdf_research_one(
    paper_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PdfResearchOneResponse:
    """Re-search the open-access PDF of one ``needs_pdf`` paper (any user): re-queues
    its ``pdf_search`` work at the lowest priority through the normal queue (a found PDF then
    continues through parse and analyze). Idempotent — a paper that already has a queued/running
    item is skipped and reported, not an error. 404 for an unknown paper, 409 when the paper is
    not waiting for a PDF, 409 ``not_in_library`` for a reference."""
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    _require_library(paper)
    paper, skipped = await pdf_research.research_one_paper(session, paper_id, enqueued_by=user.id)
    if paper is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    if skipped == pdf_research.SKIP_NOT_NEEDS_PDF:
        raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail=skipped)
    enqueued = skipped is None
    if enqueued:
        await session.commit()
    return PdfResearchOneResponse(paper_id=paper_id, enqueued=enqueued, skipped=skipped)


# ---------------------------------------------------------------------------
# Human overrides and reprocess
# ---------------------------------------------------------------------------


async def _active_paper_type(session: AsyncSession, key: str) -> PaperType:
    """The active ``paper_types`` row for ``key``; raises 404 when unknown."""
    row = (
        await session.execute(
            select(PaperType).where(PaperType.key == key, PaperType.active.is_(True))
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND, detail=f"unknown paper type key: {key}"
        )
    return row


@router.patch("/papers/{paper_id}", response_model=PaperDetail)
async def patch_paper(
    paper_id: UUID,
    body: PaperPatchRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaperDetail:
    """Human overrides on a paper (design §11). The paper-type override upserts the
    ``paper_classifications`` row with ``source = human`` — reprocessing never touches it, and
    the LLM's answer stays visible as ``llm_suggestion`` in the detail response. Setting
    ``primary_type = null`` (with no other field set) clears the human override, making the LLM
    classification effective again. 404 for an unknown paper or an unknown type key; the ``llm``
    row is never modified. 409 ``not_in_library`` on a reference (human overrides are a
    library-paper write)."""
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    _require_library(paper)
    if body.primary_type is None:
        if (
            body.secondary_types is not None
            or body.confidence is not None
            or body.rationale is not None
        ):
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="primary_type is required to set secondary_types/confidence/rationale; "
                "send primary_type: null alone to clear the override",
            )
        await session.execute(
            delete(PaperClassification).where(
                PaperClassification.paper_id == paper_id,
                PaperClassification.source == ClassificationSource.HUMAN,
            )
        )
    else:
        primary = await _active_paper_type(session, body.primary_type)
        secondary_keys = body.secondary_types or []
        secondary_rows = (
            (
                await session.execute(
                    select(PaperType).where(
                        PaperType.key.in_(secondary_keys), PaperType.active.is_(True)
                    )
                )
            )
            .scalars()
            .all()
        )
        known = {row.key for row in secondary_rows}
        unknown = [key for key in secondary_keys if key not in known]
        if unknown:
            raise HTTPException(
                status_code=http_status.HTTP_404_NOT_FOUND,
                detail=f"unknown paper type keys: {', '.join(sorted(unknown))}",
            )
        # A human override defaults to full confidence (the user decided); the LLM row is kept.
        confidence = body.confidence if body.confidence is not None else 1.0
        existing = (
            await session.execute(
                select(PaperClassification).where(
                    PaperClassification.paper_id == paper_id,
                    PaperClassification.source == ClassificationSource.HUMAN,
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            session.add(
                PaperClassification(
                    paper_id=paper_id,
                    primary_type_id=primary.id,
                    secondary_type_ids=[row.id for row in secondary_rows],
                    confidence=confidence,
                    rationale=body.rationale,
                    source=ClassificationSource.HUMAN,
                    paper_type_version=primary.version,
                )
            )
        else:
            existing.primary_type_id = primary.id
            existing.secondary_type_ids = [row.id for row in secondary_rows]
            existing.confidence = confidence
            existing.rationale = body.rationale
            existing.paper_type_version = primary.version
        await session.flush()
    await session.commit()
    return await _detail(session, paper, user.id)


@router.post("/papers/{paper_id}/reprocess", response_model=PaperDetail)
async def reprocess_paper(
    paper_id: UUID,
    body: ReprocessRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaperDetail:
    """Re-run pipeline steps for one paper (design §11): enqueues a ``reprocess``
    ``queue_items`` row at priority 80 with ``start_step`` = the first requested step and
    ``queue_items.steps`` = the requested subset (set on the returned item id in the same
    transaction — the frozen ``Enqueuer`` protocol has no ``steps`` argument; see
    :func:`paperz.admin.reprocess.enqueue_reprocess`). ``substeps`` is passed through
    the same way to ``queue_items.analysis_substeps`` (e.g. ``["label"]`` for a labelling-only
    reprocess). Returns the updated detail.

    404 for an unknown paper, 409 when the paper already has an open queue item (the enqueuer
    would otherwise overwrite the running item's kind/steps), 409 ``not_in_library`` on a
    reference (nothing is ever enqueued for one). Human overrides are never overwritten by the
    reprocess itself (that is the analyze step's rule)."""
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    _require_library(paper)
    if await open_item_exists(session, paper_id):
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail="paper already has an open queue item",
        )
    await enqueue_reprocess(
        session,
        paper_id=paper_id,
        steps=body.steps,
        substeps=body.substeps,
        enqueued_by=user.id,
    )
    # Build the response before committing: once committed, a worker may claim and finish the
    # item before the detail is read, and the response would no longer show the item it queued.
    detail = await _detail(session, paper, user.id)
    await session.commit()
    return detail


# ---------------------------------------------------------------------------
# Deleting a library paper (follow-up round D2)
# ---------------------------------------------------------------------------


@router.get("/papers/{paper_id}/deletion-impact", response_model=PaperDeletionImpact)
async def get_deletion_impact(
    paper_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaperDeletionImpact:
    """What deleting the paper would lose (the confirm dialog's content): title (or the
    landing URL for an untitled paper), annotation counts (total and by others), the caller's
    note flag and the other users with a note, the effective labels, the library papers citing
    it, and whether a queue item is running. One query per count (no N+1).

    404 for an unknown paper, 409 ``not_in_library`` for a reference (references are never
    deleted). Any signed-in user may ask (the same rule as reprocess)."""
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="paper not found")
    _require_library(paper)
    return await deletion_impact(session, paper, user.id)


@router.delete("/papers/{paper_id}", status_code=http_status.HTTP_204_NO_CONTENT)
async def delete_paper(
    paper_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Delete a library paper (any signed-in user, the same rule as reprocess): 204.

    In one transaction (:func:`paperz.library.delete.delete_library_paper`): the paper row is
    locked (``FOR UPDATE``) and re-checked; 404 for an unknown paper, 409 ``not_in_library``
    for a reference, 409 while a queue item is ``running`` (the worker holds the row — drop the
    item or wait; queued, parked and failed items go with the paper). Citers keep the reference
    as written (their ``citations`` rows get the raw fields where NULL, then ``cited_id`` is set
    to NULL), the references the paper cited are deleted when they became orphans, and
    everything else follows the foreign keys (cascade / SET NULL). Stored blobs are left to the
    daily blob GC, which then sees them as orphans. After the delete,
    :class:`~paperz.contracts.events.PaperDeleted` is published on ``paperz_events`` (delivered
    on the commit below). Commits in the route."""
    try:
        await delete_library_paper(session, paper_id)
    except PaperDeleteError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None
    await publish(session, PaperDeleted(paper_id=paper_id))
    await session.commit()


# ---------------------------------------------------------------------------
# Human notes on the paper page (design §4.6 user_paper_state.note_md)
# ---------------------------------------------------------------------------


@router.get("/papers/{paper_id}/notes", response_model=PaperNote)
async def get_notes(
    paper_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaperNote:
    """The caller's own note on the paper (design §4.6 ``user_paper_state.note_md``). Notes are
    private to their author: this returns only the caller's row, with
    ``note_md`` / ``updated_at`` both ``None`` when they have none yet. 404 for an unknown
    paper; 401 without a session."""
    try:
        return await notes_service.get_note(session, paper_id, user.id)
    except NotesError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None


@router.put("/papers/{paper_id}/notes", response_model=PaperNote)
async def put_notes(
    paper_id: UUID,
    body: PaperNoteUpdate,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaperNote:
    """Save the caller's note on the paper: upserts their ``user_paper_state`` row,
    leaving ``starred`` / ``read_status`` untouched (defaulted when the row is created). A
    whitespace-only ``note_md`` clears the note (``NULL``). 404 for an unknown paper, 409
    ``not_in_library`` on a reference, 422 above ``MAX_NOTE_MD_CHARS`` characters (rejected by
    the schema); 401 without a session. Commits in the route."""
    try:
        # The same note-pair advisory lock the chat confirm takes, so the two writes serialize.
        await chat_queries.lock_note_pair(session, user.id, paper_id)
        out = await notes_service.upsert_note(session, paper_id, user.id, body)
    except NotesError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None
    await session.commit()
    return out
