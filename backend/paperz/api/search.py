"""Hybrid search over papers, PDF passages and annotations (design §7).

Contract stub filled in by T40 (planning/2026-12-04-sprint-4.md): the route, its query params and
its response model are the contract the frontend codes against; **T44 implements the search
itself**. The stub answers 501 with a clear detail (and 422 for an invalid parameter combination),
so a caller can tell "not implemented" apart from "bad request". Do not register routers anywhere
else."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi import status as http_status

from paperz.auth.deps import CurrentUser
from paperz.contracts.domain import PaperStatus
from paperz.contracts.search import (
    MAX_QUERY_CHARS,
    PAGE_SIZE_DEFAULT,
    PAGE_SIZE_MAX,
    SearchMode,
    SearchScope,
)
from paperz.schemas.search import SearchResponse

router = APIRouter(tags=["search"])

_NOT_IMPLEMENTED = (
    "Search is a contract stub: T44 (sprint 4, planning/2026-12-04-sprint-4.md) implements "
    "GET /search; the parameters and response model here are the contract."
)


@router.get("/search", response_model=SearchResponse)
async def search(
    user: CurrentUser,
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
                "`library` (default): the Library list's papers, unexplored reference stubs "
                "excluded; `all`: every paper, stubs included."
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
    passages each. Offset pagination. Implemented by T44."""
    if citation_type is not None and cites is None:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="citation_type is only meaningful together with cites (the cited paper id)",
        )
    raise HTTPException(status_code=http_status.HTTP_501_NOT_IMPLEMENTED, detail=_NOT_IMPLEMENTED)
