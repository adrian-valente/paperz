"""The local graph query: ego graph by recursive CTE, library scope (design §9.2; T22).

The ego query walks ``citations`` in **both directions** (a node's outgoing references and the
in-library papers citing it) up to ``hops`` hops, restricted to in-library papers (see
:mod:`paperz.graph`), starting from the center. Node cap and ``truncated`` are applied on the
node set (ordered by hop distance, then id); edges are all ``citations`` rows between the
included nodes.

Sprint 3 (T36): each node also carries its effective label ids (``GraphNode.label_ids``, one
query per graph request, merged labels resolved, rejected rows excluded) so the graph view can
highlight one label's papers.
"""

from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.outputs import effective_type_keys, primary_type_refs
from paperz.models.labels import Label, PaperLabel
from paperz.models.papers import Citation, Paper
from paperz.queue.service import citing_counts
from paperz.schemas.graph import (
    GRAPH_NODE_CAP,
    GraphEdge,
    GraphNode,
    GraphScope,
    LocalGraphResponse,
)


def _in_library(alias: str) -> str:
    """The in-library predicate (see :mod:`paperz.graph`) for a ``papers`` alias."""
    return (
        f"{alias}.status <> 'queued' "
        f"OR EXISTS (SELECT 1 FROM queue_items qi WHERE qi.paper_id = {alias}.id)"
    )


#: The recursive ego query: ``(paper_id, hop)`` pairs reachable from the center within ``hops``
#: hops over ``citations`` in both directions. The center itself is always included (hop 0);
#: every traversed neighbor must be an in-library paper with a resolvable id. ``LIMIT :limit``
#: bounds the node set (the caller passes ``cap + 1`` to detect truncation).
_EGO_CTE_SQL = f"""
WITH RECURSIVE reachable(paper_id, hop) AS (
    SELECT CAST(:center AS uuid), 0
    UNION
    SELECT neighbor.id, r.hop + 1
    FROM reachable r
    JOIN citations c
      ON c.citing_id = r.paper_id OR c.cited_id = r.paper_id
    JOIN papers neighbor
      ON neighbor.id = CASE WHEN c.citing_id = r.paper_id THEN c.cited_id ELSE c.citing_id END
     AND neighbor.id IS NOT NULL
     AND ({_in_library("neighbor")})
    WHERE r.hop < :hops
)
SELECT paper_id, MIN(hop) AS hop
FROM reachable
GROUP BY paper_id
ORDER BY hop, paper_id
LIMIT :limit
"""

#: The library scope: all papers with status ``ready`` / ``needs_pdf`` (the task's definition),
#: newest first, capped.
_LIBRARY_NODES_SQL = """
SELECT p.id
FROM papers p
WHERE p.status IN ('ready', 'needs_pdf')
ORDER BY p.created_at DESC, p.id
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
    """Sprint 3 (T36): each paper's effective label ids — one query for all ``paper_labels`` rows
    of ``paper_ids`` joined to their label, no N+1.

    "Effective" (design §3 human overrides win, §9.5 merges): a row with ``rejected = true``
    (a human removal) removes the label from the paper's set, and a label merged into another
    (``labels.merged_into``) is reported under the target's id.
    """
    if not paper_ids:
        return {}
    rows = (
        await session.execute(
            select(
                PaperLabel.paper_id,
                PaperLabel.label_id,
                PaperLabel.rejected,
                Label.merged_into,
            )
            .join(Label, Label.id == PaperLabel.label_id)
            .where(PaperLabel.paper_id.in_(paper_ids))
        )
    ).all()
    target_of: dict[UUID, UUID] = {}
    active: dict[UUID, set[UUID]] = {}
    rejected: set[tuple[UUID, UUID]] = set()
    for paper_id, label_id, is_rejected, merged_into in rows:
        target_of[label_id] = merged_into if merged_into is not None else label_id
        if is_rejected:
            rejected.add((paper_id, label_id))
        else:
            active.setdefault(paper_id, set()).add(label_id)
    out: dict[UUID, list[UUID]] = {}
    for paper_id, label_ids in active.items():
        dropped = {target_of[label_id] for pid, label_id in rejected if pid == paper_id}
        kept = {target_of[label_id] for label_id in label_ids} - dropped
        if kept:
            out[paper_id] = sorted(kept)
    return out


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
    refs = await primary_type_refs(session, node_ids)
    counts = await citing_counts(session, node_ids)
    label_ids = await _effective_label_ids(session, node_ids)
    order = {paper_id: index for index, paper_id in enumerate(node_ids)}
    nodes = [
        GraphNode(
            id=paper.id,
            title=paper.title,
            year=paper.year,
            primary_type=refs.get(paper.id),
            status=paper.status,
            in_library_citations=counts.get(paper.id, 0),
            label_ids=label_ids.get(paper.id, []),
        )
        for paper in sorted(papers, key=lambda p: order[p.id])
    ]

    node_set = set(node_ids)
    edge_rows = (
        (
            await session.execute(
                select(Citation).where(
                    Citation.citing_id.in_(node_ids), Citation.cited_id.in_(node_ids)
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
