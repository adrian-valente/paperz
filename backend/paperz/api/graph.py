"""Local citation graph: ego graph of a paper or the whole (small) library (design §9.2).

The query lives in :mod:`paperz.graph.local`.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi import status as http_status
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import CurrentUser
from paperz.core.db import get_session
from paperz.graph.local import local_graph
from paperz.schemas.graph import GraphScope, LocalGraphResponse

router = APIRouter(tags=["graph"])


@router.get("/graph/local", response_model=LocalGraphResponse)
async def get_local_graph(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    scope: Annotated[GraphScope, Query()] = GraphScope.EGO,
    center: Annotated[
        UUID | None, Query(description="Ego-graph center paper (required for scope=ego).")
    ] = None,
    hops: Annotated[
        int, Query(ge=1, le=2, description="Hops from the center (ego scope only).")
    ] = 1,
) -> LocalGraphResponse:
    """The compact local graph (design §9.2): ``scope=ego`` with ``center`` and ``hops`` (1-2)
    returns the paper's ego graph (recursive CTE over ``citations``; the center may be a
    reference, which then yields exactly its library citers — see :mod:`paperz.graph`);
    ``scope=library`` returns all library papers plus the references they cite
    (``center``/``hops`` ignored).
    Nodes are library papers plus references (``in_library`` marks them); nodes carry the
    effective primary type (color), in-library citation count (size) and status (``needs_pdf``
    renders dashed) — reference nodes carry no type or labels; edges come only from library
    citers and carry their effective citation-type keys (color). The response is capped at
    ``node_cap`` nodes, with ``truncated`` set when nodes were dropped.

    422 when ``scope=ego`` without ``center``; 404 for an unknown center paper."""
    if scope is GraphScope.EGO and center is None:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="scope=ego requires a center paper id",
        )
    try:
        return await local_graph(session, scope=scope, center=center, hops=hops)
    except LookupError:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND, detail="center paper not found"
        ) from None
