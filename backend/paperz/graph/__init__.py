"""Local citation graph queries (design §9.2; T22).

``GET /graph/local`` renders two scopes: the ego graph of a paper (``center`` + ``hops``, 1-2) and
the whole library when it is small (``scope=library``: all papers with status ``ready`` /
``needs_pdf``). Nodes are compact (id, title, year, primary type, status, in-library citation
count, effective label ids — T36); edges carry the effective citation-type keys. The response is
capped at :data:`~paperz.schemas.graph.GRAPH_NODE_CAP` nodes with ``truncated`` set when nodes
were dropped.

**"In-library" definition (binding):** a paper is in the graph's library when it is *not an
unexplored stub* — operationally, when ``papers.status <> 'queued'`` **or** it has any
``queue_items`` row (explored or in flight). This matches ``run_counts``' ``unexplored`` bucket
(papers with no queue item discovered beyond the max depth): those reference stubs are
excluded, everything else is included. The ego center itself is always included.
"""

from paperz.graph import local

__all__ = ["local"]
