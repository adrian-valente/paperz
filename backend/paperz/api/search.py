"""Hybrid search over papers, PDF passages and annotations (design §7).

``GET /search`` is built on :mod:`paperz.search`: five ranked lists (paper/chunk/annotation full
text, paper/chunk vectors) fused with RRF and grouped by paper with up to
``MAX_PASSAGES_PER_PAPER`` passages and highlighted snippets, scope and filters, offset
pagination, and the query embedding with its degraded fallback (``hybrid``) / 503 (``semantic``).

:func:`get_llm_client` builds the API's LLM client once per app (cached on ``app.state``, like
:func:`paperz.api.files.get_blob_store`) through :func:`paperz.llm.build_llm_client` with the
app's session factory — so the query embedding goes
through the LLM cache and usage recording (task ``embed``, no paper id) — and tests override the
dependency with :class:`paperz.contracts.fakes.FakeLlmClient`. The litellm import stays inside the
dependency, so the API process does not import litellm at startup.

``POST /admin/search/embeddings`` (admin) is the embedding-coverage backfill:
``estimate_only=true`` counts the library papers whose paper embedding is missing or stale (or
that have chunks without embeddings) and estimates the cost; ``estimate_only=false`` enqueues one
``reprocess`` item per paper restricted to the ``embed`` sub-step.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi import status as http_status
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import AdminUser, CurrentUser
from paperz.contracts.domain import PaperStatus
from paperz.contracts.llm import LlmClient
from paperz.contracts.search import (
    MAX_QUERY_CHARS,
    PAGE_SIZE_DEFAULT,
    PAGE_SIZE_MAX,
    SearchMode,
    SearchScope,
)
from paperz.core.db import get_session
from paperz.schemas.search import (
    SearchEmbeddingsBackfillRequest,
    SearchEmbeddingsBackfillResponse,
    SearchResponse,
)
from paperz.search import backfill
from paperz.search.engine import QueryEmbeddingUnavailable, SearchParams, run_search

router = APIRouter(tags=["search"])


async def get_llm_client(request: Request) -> LlmClient:
    """The app's LLM client, built once per app and cached on ``app.state`` (the same pattern as
    :func:`paperz.api.files.get_blob_store`): :func:`paperz.llm.build_llm_client` over the app's
    session factory, so the search's query embedding goes through the Postgres LLM cache and
    usage recorder. Tests override this dependency with a fake client."""
    client: LlmClient | None = getattr(request.app.state, "llm_client", None)
    if client is None:
        # Lazy import: the analyze package (and litellm) must not load at API startup.
        from paperz.llm import build_llm_client

        client = build_llm_client(request.app.state.settings, request.app.state.sessionmaker)
        request.app.state.llm_client = client
    return client


@router.get("/search", response_model=SearchResponse)
async def search(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    llm: Annotated[LlmClient, Depends(get_llm_client)],
    q: Annotated[
        str,
        Query(
            min_length=1,
            max_length=MAX_QUERY_CHARS,
            description="The query text (full text and/or semantic, per `mode`).",
        ),
    ],
    mode: Annotated[
        SearchMode,
        Query(
            description="Which ranked lists to fuse: `hybrid` (default), `fulltext`, `semantic`."
        ),
    ] = SearchMode.HYBRID,
    scope: Annotated[
        SearchScope,
        Query(
            description=(
                "Search is library-only: every scope searches the Library list's papers "
                "(``papers.in_library``); references never appear. `library` is the default; "
                "`all` is accepted for compatibility and searches the same set."
            )
        ),
    ] = SearchScope.LIBRARY,
    type: Annotated[
        str | None,
        Query(description="Only papers whose effective primary type has this `paper_types.key`."),
    ] = None,
    label_id: Annotated[
        UUID | None, Query(description="Only papers carrying this label effectively.")
    ] = None,
    pool_id: Annotated[
        UUID | None, Query(description="Only papers carrying a label of this pool.")
    ] = None,
    year_from: Annotated[int | None, Query(ge=1000, le=3000)] = None,
    year_to: Annotated[int | None, Query(ge=1000, le=3000)] = None,
    status: Annotated[PaperStatus | None, Query()] = None,
    cites: Annotated[
        UUID | None,
        Query(description="Only papers citing this library paper (`citations.cited_id`)."),
    ] = None,
    citation_type: Annotated[
        str | None,
        Query(
            description=(
                "Only with `cites`: restrict to edges of this `citation_types.key` "
                "(e.g. papers that `uses_data` from X). 422 without `cites`."
            )
        ),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=PAGE_SIZE_MAX)] = PAGE_SIZE_DEFAULT,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SearchResponse:
    """Hybrid search (design §7): full text over `papers.search_tsv`, chunks and annotations plus
    semantic over paper and chunk vectors, fused with RRF and grouped by paper with up to 3
    passages each. Offset pagination. Built on :mod:`paperz.search`.

    Library-only: every mode and filter searches the library papers (``papers.in_library``);
    references never match, in the paper lists or in the passage/annotation results.

    The query embedding is one synchronous ``embed`` call bounded by
    ``QUERY_EMBEDDING_TIMEOUT_S``; when it cannot run, ``hybrid`` answers full text only with
    ``degraded`` set, and ``semantic`` answers 503."""
    if citation_type is not None and cites is None:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="citation_type is only meaningful together with cites (the cited paper id)",
        )
    params = SearchParams(
        q=q,
        mode=mode,
        scope=scope,
        type=type,
        label_id=label_id,
        pool_id=pool_id,
        year_from=year_from,
        year_to=year_to,
        status=status,
        cites=cites,
        citation_type=citation_type,
        limit=limit,
        offset=offset,
    )
    try:
        return await run_search(session, llm=llm, params=params)
    except QueryEmbeddingUnavailable as exc:
        raise HTTPException(
            status_code=http_status.HTTP_503_SERVICE_UNAVAILABLE, detail=exc.reason
        ) from None


@router.post("/admin/search/embeddings", response_model=SearchEmbeddingsBackfillResponse)
async def embeddings_backfill(
    body: SearchEmbeddingsBackfillRequest,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> SearchEmbeddingsBackfillResponse:
    """The embedding-coverage backfill (admin): every **library** paper gets a current
    paper embedding — abstract-only ``needs_pdf`` papers included (the ``embed`` sub-step runs on
    the abstract basis there), and parsed papers whose embedding or chunk embeddings are missing
    or stale.

    ``estimate_only=true`` (the default) only counts the covered papers and estimates the cost
    (observed per-token price of ``embed`` calls in ``llm_usage``, else LiteLLM's price for the
    embed model). ``estimate_only=false`` additionally enqueues one ``reprocess`` queue item per
    paper restricted to the ``embed`` sub-step (``analysis_substeps = [embed]``), priority 80 —
    papers that already have an open queue item are skipped."""
    papers = await backfill.stale_embedding_papers(session)
    tokens, cost, basis = await backfill.estimate_embedding_backfill(session, papers)
    enqueued: int | None = None
    if not body.estimate_only:
        enqueued = await backfill.enqueue_embedding_backfill(session, papers, enqueued_by=user.id)
        await session.commit()
    return SearchEmbeddingsBackfillResponse(
        estimate_only=body.estimate_only,
        papers=len(papers),
        estimated_calls=len(papers),
        estimated_tokens=tokens,
        estimated_cost_usd=cost,
        basis=basis,
        enqueued=enqueued,
    )
