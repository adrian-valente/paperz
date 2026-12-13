"""Local citation graph queries (design §9.2).

``GET /graph/local`` renders two scopes: the ego graph of a paper (``center`` + ``hops``, 1-2) and
the whole library when it is small (``scope=library``). **Nodes are the library papers plus the
references they cite**; edges only come from library citers (a reference node has no outgoing
edges). Nodes are compact (id, title, year, primary type, status, ``in_library``, in-library
citation count, effective label ids); reference nodes never carry analysis outputs (no primary
type, no label ids); edges carry the effective citation-type keys. The response is capped at
:data:`~paperz.schemas.graph.GRAPH_NODE_CAP` nodes with ``truncated`` set when nodes were
dropped.

**"In-library" definition (binding):** a paper is in the graph's library exactly when
``papers.in_library`` is true — the papers the user added. Every other paper is a reference. The
ego center itself is always included, so centring on a reference yields the reference plus its
library citers.
"""

from paperz.graph import local

__all__ = ["local"]
