"""The graph node payload carries each paper's effective label ids (design §9.2, §9.5).

``GET /graph/local`` nodes have ``label_ids``: the paper's current ``paper_labels`` rows
(non-rejected) with merged labels resolved to their merge target, fetched in **one query** per
graph request (no N+1) by ``paperz.graph.local._effective_label_ids``. A human removal
(``rejected = true``) excludes the label from the payload, even when the kept LLM row is still
there. Tests run against the per-worktree Postgres inside a rolled-back transaction.
"""

from uuid import UUID

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus
from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.graph.local import local_graph
from paperz.models.labels import Label, LabelPool, PaperLabel
from paperz.models.papers import Paper
from paperz.schemas.graph import GraphScope, LocalGraphResponse
from tests.test_api_analysis_support import make_paper
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db


async def _pool(db: AsyncSession, name: str = "Topics") -> LabelPool:
    pool = LabelPool(name=name, description=f"{name} pool")
    db.add(pool)
    await db.flush()
    return pool


async def _label(
    db: AsyncSession, pool: LabelPool, name: str, *, merged_into: UUID | None = None
) -> Label:
    label = Label(
        pool_id=pool.id,
        name=name,
        description=name,
        created_by=LabelCreatedBy.LLM,
        merged_into=merged_into,
    )
    db.add(label)
    await db.flush()
    return label


async def _paper_label(
    db: AsyncSession,
    paper: Paper,
    label: Label,
    *,
    source: PaperLabelSource = PaperLabelSource.LLM,
    rejected: bool = False,
) -> PaperLabel:
    row = PaperLabel(
        paper_id=paper.id,
        label_id=label.id,
        source=source,
        rejected=rejected,
        confidence=0.9 if source is PaperLabelSource.LLM else None,
        rationale="rationale" if source is PaperLabelSource.LLM else None,
    )
    db.add(row)
    await db.flush()
    return row


async def _fixture(db: AsyncSession) -> tuple[Paper, Paper, Paper, Paper, Label, Label]:
    """p1: LLM label; p2: a merged label (must be reported under the target); p3: a human-removed
    label (LLM row kept next to the rejected human row — must be excluded); p4: a human-added
    label; plus an unlabelled paper."""
    pool = await _pool(db)
    target = await _label(db, pool, "Graph neural networks")
    merged = await _label(db, pool, "GNNs", merged_into=target.id)
    p1 = await make_paper(db, title="P1", in_library=True)
    p2 = await make_paper(db, title="P2", in_library=True)
    p3 = await make_paper(db, title="P3", in_library=True)
    p4 = await make_paper(db, title="P4", in_library=True)
    await make_paper(db, title="P5", in_library=True)
    await _paper_label(db, p1, target)
    await _paper_label(db, p2, merged)
    await _paper_label(db, p3, target, source=PaperLabelSource.LLM, rejected=False)
    await _paper_label(db, p3, target, source=PaperLabelSource.HUMAN, rejected=True)
    await _paper_label(db, p4, target, source=PaperLabelSource.HUMAN)
    await db.flush()
    return p1, p2, p3, p4, target, merged


async def test_library_scope_label_ids(db_session: AsyncSession) -> None:
    p1, p2, p3, p4, target, _merged = await _fixture(db_session)
    graph = await local_graph(db_session, scope=GraphScope.LIBRARY, center=None, hops=1)
    by_id = {node.id: node for node in graph.nodes}
    assert by_id[p1.id].label_ids == [target.id]
    # The merged label is resolved to its target.
    assert by_id[p2.id].label_ids == [target.id]
    # Rejected (human-removed) labels are excluded, even with the LLM row present.
    assert by_id[p3.id].label_ids == []
    # Human-added (non-rejected) labels count.
    assert by_id[p4.id].label_ids == [target.id]
    # Unlabelled papers carry an empty list.
    unlabelled = next(node for node in graph.nodes if node.title == "P5")
    assert unlabelled.label_ids == []


async def test_ego_scope_label_ids(db_session: AsyncSession) -> None:
    p1, _p2, _p3, _p4, target, _merged = await _fixture(db_session)
    graph = await local_graph(db_session, scope=GraphScope.EGO, center=p1.id, hops=1)
    by_id = {node.id: node for node in graph.nodes}
    assert by_id[p1.id].label_ids == [target.id]


async def test_rejected_row_alone_excludes_the_label(db_session: AsyncSession) -> None:
    pool = await _pool(db_session)
    label = await _label(db_session, pool, "Transformers")
    paper = await make_paper(db_session, title="Solo", in_library=True)
    await _paper_label(db_session, paper, label, source=PaperLabelSource.HUMAN, rejected=True)
    graph = await local_graph(db_session, scope=GraphScope.LIBRARY, center=None, hops=1)
    node = next(node for node in graph.nodes if node.id == paper.id)
    assert node.label_ids == []


async def test_graph_api_returns_label_ids(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    p1, _p2, _p3, _p4, target, _merged = await _fixture(db)
    response = await client.get("/api/v1/graph/local", params={"scope": "library", "hops": 1})
    assert response.status_code == 200
    graph = LocalGraphResponse.model_validate(response.json())
    by_id = {node.id: node for node in graph.nodes}
    assert str(target.id) in [str(label_id) for label_id in by_id[p1.id].label_ids]
    assert by_id[p1.id].status == PaperStatus.READY
