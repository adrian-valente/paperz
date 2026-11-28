"""Local citation graph: ego graph of a paper or the whole (small) library (design §9.2).

Placeholder pre-registered by T13 (planning/2026-11-28-sprint-2.md): T19 adds the schemas and
route stubs, T22 implements them. Do not register routers anywhere else.

T19 stub style (as in T8a): the handler returns a fixed, schema-valid example graph and never
touches the database, so the graph view (T24) can be built against the contract now. T22
replaces the body with the recursive-CTE ego query (``center`` + ``hops``, or ``scope=library``),
capped at ``node_cap`` nodes with ``truncated`` set when the cap was hit. Paths, query
parameters, models and status codes are the contract.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi import status as http_status

from paperz.auth.deps import CurrentUser
from paperz.contracts.domain import PaperStatus
from paperz.schemas.analysis import TypeRef
from paperz.schemas.graph import (
    GRAPH_NODE_CAP,
    GraphEdge,
    GraphNode,
    GraphScope,
    LocalGraphResponse,
)

router = APIRouter(tags=["graph"])

_CENTER_ID = UUID("11111111-3333-4333-8333-333333333333")
_REFERENCE_ID = UUID("22222222-3333-4333-8333-333333333333")
_DEPTH2_ID = UUID("44444444-3333-4333-8333-333333333333")


def _example_graph() -> LocalGraphResponse:
    """The example ego graph the T19 stub returns: the center paper (a method paper), one of
    its references and one depth-2 paper, with typed edges."""
    nodes = [
        GraphNode(
            id=_CENTER_ID,
            title="Attention Is All You Need",
            year=2017,
            primary_type=TypeRef(key="method", name="Method / tool / algorithm"),
            status=PaperStatus.READY,
            in_library_citations=3,
        ),
        GraphNode(
            id=_REFERENCE_ID,
            title="Deep Residual Learning for Image Recognition",
            year=2016,
            primary_type=TypeRef(key="method", name="Method / tool / algorithm"),
            status=PaperStatus.READY,
            in_library_citations=12,
        ),
        GraphNode(
            id=_DEPTH2_ID,
            title="ImageNet Classification with Deep Convolutional Networks",
            year=2012,
            primary_type=TypeRef(key="observation", name="Observation / new data"),
            status=PaperStatus.NEEDS_PDF,
            in_library_citations=40,
        ),
    ]
    edges = [
        GraphEdge(source=_CENTER_ID, target=_REFERENCE_ID, types=["uses_method"]),
        GraphEdge(source=_REFERENCE_ID, target=_DEPTH2_ID, types=["builds_on", "compares_against"]),
    ]
    return LocalGraphResponse(nodes=nodes, edges=edges, truncated=False, node_cap=GRAPH_NODE_CAP)


@router.get("/graph/local", response_model=LocalGraphResponse)
async def get_local_graph(
    user: CurrentUser,
    scope: Annotated[GraphScope, Query()] = GraphScope.EGO,
    center: Annotated[
        UUID | None, Query(description="Ego-graph center paper (required for scope=ego).")
    ] = None,
    hops: Annotated[
        int, Query(ge=1, le=2, description="Hops from the center (ego scope only).")
    ] = 1,
) -> LocalGraphResponse:
    """The compact local graph (design §9.2): ``scope=ego`` with ``center`` and ``hops`` (1-2)
    returns the paper's ego graph; ``scope=library`` returns the whole library when it is small
    (``center``/``hops`` ignored). Nodes carry the primary type (color), in-library citation
    count (size) and status (``needs_pdf`` renders dashed); edges carry their citation types
    (color). The response is capped at ``node_cap`` nodes, with ``truncated`` set when nodes
    were dropped.

    T19 stub: returns the example graph. T22 implements the query (recursive CTE, 422 when
    ``scope=ego`` without ``center``).
    """
    if scope is GraphScope.EGO and center is None:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="scope=ego requires a center paper id",
        )
    return _example_graph()
