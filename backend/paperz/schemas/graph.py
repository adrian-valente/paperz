"""API schemas for the local citation graph (design §9.2).

``GET /graph/local`` returns the compact node/edge arrays the Cytoscape view renders: node color
= primary paper type, node size = ``in_library_citations``, dashed = ``needs_pdf`` (the
``status``); edge color = the edge's citation ``types``. Edges point from the citing paper to
the cited paper (``source`` -> ``target``).
"""

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, Field

from paperz.contracts.domain import PaperStatus
from paperz.schemas.analysis import TypeRef

#: Hard cap on nodes returned by one ``GET /graph/local`` call (design §9.2, usable up to ~2k
#: nodes in the local view); ``truncated`` tells the client the graph was cut at the cap.
GRAPH_NODE_CAP = 2000


class GraphScope(StrEnum):
    EGO = "ego"
    """The ego graph of ``center`` out to ``hops`` hops (1-2)."""
    LIBRARY = "library"
    """All library papers plus the references they cite (used when the library is small)."""


class GraphNode(BaseModel):
    """A compact paper node: enough to render and to open the side panel (tldr comes from the
    paper detail, fetched on click)."""

    id: UUID
    title: str | None
    year: int | None
    primary_type: TypeRef | None = None
    """Effective primary paper type; ``None`` when not analyzed (or overridden to none) — and
    always ``None`` for reference nodes (``in_library = false``), which carry no analysis
    outputs."""
    status: PaperStatus
    in_library: bool
    """True for library papers (the user added them); False for reference nodes (cited by a
    library paper but never added)."""
    in_library_citations: int = 0
    """How many in-library papers cite this one (node size, design §9.2)."""
    label_ids: list[UUID] = Field(default_factory=list)
    """The paper's **effective** label ids — current (non-rejected) ``paper_labels``
    rows with merged labels resolved to their merge target (design §9.5) — one query per graph
    request; always empty for reference nodes. The graph view's "highlight label" control dims
    the nodes that do not carry the highlighted label. Compact (ids only) so a 2k-node payload
    stays small."""


class GraphEdge(BaseModel):
    """One citation edge: ``source`` cites ``target``."""

    source: UUID
    target: UUID
    types: list[str] = Field(default_factory=list)
    """Citation-type keys of the edge (edge color); empty when not yet classified — the classifier
    gives context-less edges ``background`` with low confidence."""


class LocalGraphResponse(BaseModel):
    """``GET /graph/local`` response: compact nodes and edges plus the truncation flag."""

    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool = False
    """True when the graph hit ``node_cap`` and nodes were dropped."""
    node_cap: int = GRAPH_NODE_CAP
