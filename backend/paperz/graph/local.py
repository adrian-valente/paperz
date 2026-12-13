"""The local graph query: ego graph by recursive CTE, library scope (design §9.2).

Nodes are the **library papers plus the references they cite** (papers with
``in_library = false``, faded and smaller in the view — see :mod:`paperz.graph`):

- the ego query walks ``citations`` from the center: from a **library** node it follows its
  outgoing edges to any cited paper (library or reference) and its incoming edges to its
  **library** citers; from a **reference** node only its library citers (centring on a
  reference yields exactly them). Up to ``hops`` hops; the center itself is always included.
- the library scope is all library papers plus every paper they cite.

**Edges only come from library citers**: an edge is kept only when the citing paper is in the
library, so reference nodes have no outgoing edges. Reference nodes never carry analysis
outputs: ``primary_type`` and ``label_ids`` stay empty for them (their stored rows are hidden,
not deleted). Node cap and ``truncated`` are applied on the node set (ego: ordered by hop
distance, then id; library: library papers first, then newest); edges are the kept ``citations``
rows between the included nodes.

Each library node also carries its effective label ids (``GraphNode.label_ids``, one query per
graph request, merged labels resolved, rejected rows excluded) so the graph view can highlight
one label's papers.
"""

from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.outputs import effective_type_keys, library_citing_counts, primary_type_refs
from paperz.labels import effective
from paperz.models.papers import Citation, Paper
from paperz.schemas.graph import (
    GRAPH_NODE_CAP,
    GraphEdge,
    GraphNode,
    GraphScope,
    LocalGraphResponse,
)

#: The recursive ego query: ``(paper_id, hop)`` pairs reachable from the center within ``hops``
#: hops over ``citations``. The center itself is always included (hop 0). From a library node
#: (``cur.in_library``) both directions are followed — any cited paper on an outgoing edge, and
#: only in-library citers on an incoming edge; from a reference node only its in-library citers
#: are followed. ``LIMIT :limit`` bounds the node set (the caller passes ``cap + 1`` to detect
#: truncation).
_EGO_CTE_SQL = """
WITH RECURSIVE reachable(paper_id, hop) AS (
    SELECT CAST(:center AS uuid), 0
    UNION
    SELECT neighbor.id, r.hop + 1
    FROM reachable r
    JOIN papers cur
      ON cur.id = r.paper_id
    JOIN citations c
      ON c.citing_id = r.paper_id OR c.cited_id = r.paper_id
    JOIN papers neighbor
      ON neighbor.id = CASE WHEN c.citing_id = r.paper_id THEN c.cited_id ELSE c.citing_id END
     AND neighbor.id IS NOT NULL
     AND (
           (c.citing_id = r.paper_id AND cur.in_library)
           OR (c.cited_id = r.paper_id AND neighbor.in_library)
         )
    WHERE r.hop < :hops
)
SELECT paper_id, MIN(hop) AS hop
FROM reachable
GROUP BY paper_id
ORDER BY hop, paper_id
LIMIT :limit
"""

#: The library scope: all library papers plus every paper they cite (the references), library
#: papers first, then newest, capped.
_LIBRARY_NODES_SQL = """
SELECT p.id
FROM papers p
WHERE p.in_library
   OR p.id IN (
        SELECT c.cited_id
        FROM citations c
        JOIN papers citer ON citer.id = c.citing_id
        WHERE citer.in_library AND c.cited_id IS NOT NULL
   )
ORDER BY p.in_library DESC, p.created_at DESC, p.id
LIMIT :limit
"""


async def _node_ids(
    session: AsyncSession, scope: GraphScope, center: UUID | None, hops: int, cap: int
) -> tuple[list[UUID], bool]:
    """The graph's node ids (at most ``cap``) and whether the uncapped graph was larger."""
    if scope is GraphScope.LIBRARY:
        rows = (await session.execute(text(_LIBRARY_NODES_SQL), {"limit": cap + 1})).scalars().all()
        return list(rows)[:cap], len(rows) > cap
    assert center is not None
    rows = (
        await session.execute(
            text(_EGO_CTE_SQL), {"center": center, "hops": hops, "limit": cap + 1}
        )
    ).all()
    ids = [row.paper_id for row in rows]
    return ids[:cap], len(ids) > cap


async def _effective_label_ids(
    session: AsyncSession, paper_ids: list[UUID]
) -> dict[UUID, list[UUID]]:
    """Each paper's effective label ids — one query for all ``paper_labels`` rows of
    ``paper_ids``, no N+1.

    "Effective" (design §3 human overrides win, §9.5 merges) is the shared rule of
    :mod:`paperz.labels.effective`: a row with ``rejected = true`` (a human removal) removes
    the label from the paper's set, and a label merged into another (``labels.merged_into``) is
    reported under the target's id.
    """
    if not paper_ids:
        return {}
    pairs = (await session.execute(effective.effective_label_pairs(paper_ids))).all()
    out: dict[UUID, list[UUID]] = {}
    for paper_id, label_id in pairs:
        out.setdefault(paper_id, []).append(label_id)
    return {paper_id: sorted(label_ids) for paper_id, label_ids in out.items()}


async def local_graph(
    session: AsyncSession,
    *,
    scope: GraphScope,
    center: UUID | None,
    hops: int,
    cap: int = GRAPH_NODE_CAP,
) -> LocalGraphResponse:
    """The compact local graph (design §9.2). Raises ``LookupError`` when an ego ``center`` is
    not a known paper (the API maps it to 404), ``ValueError`` for ``scope=ego`` without a
    center."""
    if scope is GraphScope.EGO:
        if center is None:
            raise ValueError("scope=ego requires a center paper id")
        if await session.get(Paper, center) is None:
            raise LookupError(f"paper {center} not found")
    node_ids, truncated = await _node_ids(session, scope, center, hops, cap)
    if not node_ids:
        return LocalGraphResponse(nodes=[], edges=[], truncated=truncated, node_cap=cap)

    papers = (await session.execute(select(Paper).where(Paper.id.in_(node_ids)))).scalars().all()
    library_ids = [p.id for p in papers if p.in_library]
    # Reference nodes never carry analysis outputs: no primary type, no label ids.
    refs = await primary_type_refs(session, library_ids)
    counts = await library_citing_counts(session, node_ids)
    label_ids = await _effective_label_ids(session, library_ids)
    order = {paper_id: index for index, paper_id in enumerate(node_ids)}
    nodes = [
        GraphNode(
            id=paper.id,
            title=paper.title,
            year=paper.year,
            primary_type=refs.get(paper.id) if paper.in_library else None,
            status=paper.status,
            in_library=paper.in_library,
            in_library_citations=counts.get(paper.id, 0),
            label_ids=label_ids.get(paper.id, []) if paper.in_library else [],
        )
        for paper in sorted(papers, key=lambda p: order[p.id])
    ]

    node_set = set(node_ids)
    # Edges only from library citers: the citing paper must be in the library and both
    # endpoints must be in the node set.
    edge_rows = (
        (
            await session.execute(
                select(Citation)
                .join(Paper, Paper.id == Citation.citing_id)
                .where(
                    Citation.citing_id.in_(node_ids),
                    Citation.cited_id.in_(node_ids),
                    Paper.in_library.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    type_keys = await effective_type_keys(session, [row.id for row in edge_rows])
    edges: list[GraphEdge] = []
    for row in edge_rows:
        if row.cited_id is not None and row.cited_id in node_set:
            edges.append(
                GraphEdge(
                    source=row.citing_id, target=row.cited_id, types=type_keys.get(row.id, [])
                )
            )
    return LocalGraphResponse(nodes=nodes, edges=edges, truncated=truncated, node_cap=cap)
