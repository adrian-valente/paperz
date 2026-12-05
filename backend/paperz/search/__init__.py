"""Hybrid search engine (design §7; planning/2026-12-04-sprint-4.md T44).

The package behind ``GET /search`` (:mod:`paperz.api.search`):

- :mod:`paperz.search.query` — query parsing: ``websearch_to_tsquery('english', q)`` semantics
  with prefix matching on the last term while typing, never raising on odd input;
- :mod:`paperz.search.scope` — the search scope (the Library list's resolved-only predicate,
  shared with ``GET /papers``) and the filter predicate (type, label, pool, year range, status,
  cites + citation type) applied to every ranked list **before** ranking;
- :mod:`paperz.search.engine` — the five ranked lists (paper full text, chunk full text, annotation
  full text, paper vectors, chunk vectors), their reciprocal-rank-fusion at the paper level, the
  grouping into results with up to ``MAX_PASSAGES_PER_PAPER`` passages, and the query embedding with
  its degraded fallback;
- :mod:`paperz.search.snippets` — ``ts_headline`` snippets as ``[{text, match}]`` segments;
- :mod:`paperz.search.backfill` — the embedding-coverage backfill (objective 5): the estimate and
  the enqueue of ``reprocess`` items restricted to the ``embed`` sub-step.

The vocabulary and limits come from the frozen :mod:`paperz.contracts.search`. Nothing in this
package imports the LLM layer at module import time (the API process does not import litellm at
startup); the price lookup for the backfill estimate imports :mod:`paperz.llm` lazily inside the
function that needs it.
"""

from paperz.search.engine import SearchParams, run_search
from paperz.search.scope import library_predicate

__all__ = [
    "SearchParams",
    "library_predicate",
    "run_search",
]
