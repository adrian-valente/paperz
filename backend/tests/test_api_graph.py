"""The local citation graph (GET /graph/local) — ego scope (recursive CTE, both
directions, in-library papers only) and the library scope, node cap / truncation, edge types,
node fields. Also unit tests of the cap at the service level.

All tests run against the per-worktree Postgres inside a rolled-back transaction.
"""

from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, QueueItemState
from paperz.graph.local import local_graph
from paperz.models.papers import Paper
from paperz.schemas.graph import GRAPH_NODE_CAP, GraphScope, LocalGraphResponse
from tests.test_api_analysis_support import (
    make_citation,
    make_citation_classification,
    make_citation_type,
    make_classification,
    make_paper,
    make_paper_type,
    make_queue_item,
)
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
async def _clear_seeded_taxonomy(db: AsyncSession) -> None:
    """Migration 0008 seeds version-1 active rows into ``paper_types`` / ``citation_types``
    / ``prompt_templates``. These tests create their own taxonomy rows with the same keys, so each
    test starts from empty tables (the outer transaction rolls the delete back)."""
    for table in ("prompt_templates", "citation_types", "paper_types"):
        await db.execute(text(f"DELETE FROM {table}"))


CENTER = UUID("11111111-1111-4111-8111-111111111111")


async def _library_fixture(db: AsyncSession) -> tuple[Paper, Paper, Paper, Paper, Paper]:
    """A small graph: center cites B; C cites center (in-edge); B cites E (hop 2); D is a
    reference (not in the library) cited by center and must be excluded."""
    center = await make_paper(db, title="Center", status=PaperStatus.READY, in_library=True)
    b = await make_paper(db, title="B", status=PaperStatus.READY, in_library=True)
    c = await make_paper(db, title="C", status=PaperStatus.READY, in_library=True)
    e = await make_paper(db, title="E", status=PaperStatus.NEEDS_PDF, in_library=True)
    d = await make_paper(
        db,
        title="D stub",
        status=PaperStatus.UNPROCESSED,
        pdf_status="unknown",
        in_library=False,
    )
    method = await make_paper_type(db, "method")
    observation = await make_paper_type(db, "observation")
    await make_classification(db, center, method)
    await make_classification(db, b, observation)
    uses_method = await make_citation_type(db, "uses_method")
    builds_on = await make_citation_type(db, "builds_on")
    edge_center_b = await make_citation(db, center, b)
    await make_citation_classification(db, edge_center_b, uses_method)
    edge_c_center = await make_citation(db, c, center)
    await make_citation_classification(db, edge_c_center, builds_on)
    await make_citation(db, b, e)  # hop 2 from center, untyped
    await make_citation(db, center, d)  # stub: not in-library
    await make_citation(db, c, None, raw_reference="raw")  # unresolved: no node
    return center, b, c, e, d


async def test_ego_graph_hops1(client: httpx.AsyncClient, authed: None, db: AsyncSession) -> None:
    center, b, c, _e, d = await _library_fixture(db)
    response = await client.get(
        "/api/v1/graph/local", params={"scope": "ego", "center": str(center.id), "hops": 1}
    )
    assert response.status_code == 200
    graph = LocalGraphResponse.model_validate(response.json())
    assert {n.id for n in graph.nodes} == {center.id, b.id, c.id}
    assert d.id not in {n.id for n in graph.nodes}  # reference (not in the library) excluded
    assert graph.truncated is False and graph.node_cap == GRAPH_NODE_CAP
    edges = {(edge.source, edge.target): edge.types for edge in graph.edges}
    assert edges[(center.id, b.id)] == ["uses_method"]
    assert edges[(c.id, center.id)] == ["builds_on"]
    by_id = {n.id: n for n in graph.nodes}
    center_type = by_id[center.id].primary_type
    assert center_type is not None and center_type.key == "method"
    b_type = by_id[b.id].primary_type
    assert b_type is not None and b_type.key == "observation"
    assert by_id[c.id].primary_type is None
    assert by_id[center.id].status is PaperStatus.READY
    # in-library citation count: center is cited by C (1), B by center (1)
    assert by_id[center.id].in_library_citations == 1
    assert by_id[b.id].in_library_citations == 1


async def test_ego_graph_hops2_includes_second_hop(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    center, b, c, e, d = await _library_fixture(db)
    response = await client.get(
        "/api/v1/graph/local", params={"scope": "ego", "center": str(center.id), "hops": 2}
    )
    graph = LocalGraphResponse.model_validate(response.json())
    assert {n.id for n in graph.nodes} == {center.id, b.id, c.id, e.id}
    assert d.id not in {n.id for n in graph.nodes}
    assert {(edge.source, edge.target) for edge in graph.edges} == {
        (center.id, b.id),
        (c.id, center.id),
        (b.id, e.id),
    }
    by_id = {n.id: n for n in graph.nodes}
    assert by_id[e.id].status is PaperStatus.NEEDS_PDF


async def test_library_scope_includes_ready_and_needs_pdf_only(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await _library_fixture(db)
    queued_in_flight = await make_paper(
        db, title="In flight", status=PaperStatus.QUEUED, pdf_status="found", in_library=True
    )
    await make_queue_item(db, queued_in_flight, state=QueueItemState.QUEUED)
    response = await client.get("/api/v1/graph/local", params={"scope": "library"})
    assert response.status_code == 200
    graph = LocalGraphResponse.model_validate(response.json())
    titles = {n.title for n in graph.nodes}
    # library scope = in-library papers; the reference stub is out, the queued
    # in-flight library paper is in
    assert {"Center", "B", "C", "E", "In flight"} <= titles
    assert "D stub" not in titles
    # edges only between included nodes (the stub edge is dropped)
    node_ids = {n.id for n in graph.nodes}
    assert all(edge.source in node_ids and edge.target in node_ids for edge in graph.edges)


async def test_graph_ego_unknown_center_404_and_validation(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    assert (
        await client.get("/api/v1/graph/local", params={"scope": "ego", "center": str(CENTER)})
    ).status_code == 404
    assert (await client.get("/api/v1/graph/local")).status_code == 422  # ego without center
    paper = await make_paper(db)
    assert (
        await client.get(
            "/api/v1/graph/local", params={"scope": "ego", "center": str(paper.id), "hops": 3}
        )
    ).status_code == 422


async def test_graph_node_cap_truncates(db: AsyncSession) -> None:
    center = await make_paper(db, in_library=True)
    others = [await make_paper(db, title=f"P{i}", in_library=True) for i in range(4)]
    for other in others:
        await make_citation(db, center, other)
    graph = await local_graph(db, scope=GraphScope.EGO, center=center.id, hops=1, cap=3)
    assert len(graph.nodes) == 3
    assert graph.truncated is True
    assert graph.node_cap == 3
    node_ids = {n.id for n in graph.nodes}
    assert all(edge.source in node_ids and edge.target in node_ids for edge in graph.edges)
    # uncapped graph is not truncated
    graph = await local_graph(db, scope=GraphScope.EGO, center=center.id, hops=1, cap=100)
    assert len(graph.nodes) == 5 and graph.truncated is False


async def test_graph_library_cap_truncates(db: AsyncSession) -> None:
    for i in range(5):
        await make_paper(db, title=f"P{i}", in_library=True)
    graph = await local_graph(db, scope=GraphScope.LIBRARY, center=None, hops=1, cap=2)
    assert len(graph.nodes) == 2 and graph.truncated is True
