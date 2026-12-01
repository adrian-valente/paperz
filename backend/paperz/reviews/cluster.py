"""Greedy embedding clustering for full review rebuilds (design §6.8; planning sprint 3 T34).

A full rebuild of a large label groups the label's papers into clusters of at most
:data:`~paperz.contracts.labels.REVIEW_CLUSTER_MAX_PAPERS` papers, purely in Python (no new
dependency — the sprint-3 decision defers Leiden to the global-graph milestone): each paper with
an embedding joins the cluster it is most similar to (max cosine similarity to a cluster member)
when that similarity is positive, and otherwise starts a new cluster; clusters never exceed the
maximum size.

Papers **without** an embedding cannot be compared: they go to the cluster of their most-cited
neighbour in the label (the in-label neighbour cited by the most of the label's papers), else to
the smallest cluster that still has room.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from paperz.contracts.labels import REVIEW_CLUSTER_MAX_PAPERS

__all__ = ["CLUSTER_MIN_SIMILARITY", "ClusterPaper", "cluster_papers", "cosine_similarity"]

#: A paper joins an existing cluster only when its best cosine similarity to a cluster member is
#: strictly above this threshold; otherwise it starts a new cluster. ``0.0`` means "any positive
#: similarity groups", which keeps orthogonal/unrelated papers in separate clusters.
CLUSTER_MIN_SIMILARITY = 0.0


@dataclass(frozen=True)
class ClusterPaper:
    """One paper of a label for clustering: its id, citation key and (optional) embedding."""

    paper_id: UUID
    citation_key: str
    embedding: list[float] | None


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity of two vectors (0.0 when either is zero or the lengths differ)."""
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return float(dot / (na * nb))


def cluster_papers(
    papers: Sequence[ClusterPaper],
    edges: Sequence[tuple[UUID, UUID]],
    *,
    max_size: int = REVIEW_CLUSTER_MAX_PAPERS,
) -> list[list[ClusterPaper]]:
    """Group ``papers`` into clusters of at most ``max_size`` (see the module docstring).

    ``edges`` are the in-label citation edges as ``(citing_id, cited_id)`` pairs; they back the
    "most-cited neighbour" rule for papers without an embedding. The result is deterministic:
    papers are processed by descending in-label degree, then citation key.
    """
    papers_by_id = {p.paper_id: p for p in papers}
    cited_count: dict[UUID, int] = {p.paper_id: 0 for p in papers}
    degree: dict[UUID, int] = {p.paper_id: 0 for p in papers}
    neighbours: dict[UUID, set[UUID]] = {p.paper_id: set() for p in papers}
    for citing, cited in edges:
        if citing in cited_count and cited in cited_count:
            cited_count[cited] += 1
            degree[citing] += 1
            degree[cited] += 1
            neighbours[citing].add(cited)
            neighbours[cited].add(citing)

    def order_key(p: ClusterPaper) -> tuple[int, str]:
        return (-degree[p.paper_id], p.citation_key)

    clusters: list[list[ClusterPaper]] = []

    def cluster_of(paper_id: UUID) -> int | None:
        for i, cluster in enumerate(clusters):
            if any(q.paper_id == paper_id for q in cluster):
                return i
        return None

    embedded = sorted((p for p in papers if p.embedding is not None), key=order_key)
    for paper in embedded:
        embedding = paper.embedding
        assert embedding is not None  # only embedded papers reach this loop
        best_index: int | None = None
        best_sim = CLUSTER_MIN_SIMILARITY
        for i, cluster in enumerate(clusters):
            if len(cluster) >= max_size:
                continue
            sim = max(cosine_similarity(embedding, q.embedding or []) for q in cluster)
            if sim > best_sim:
                best_sim = sim
                best_index = i
        if best_index is not None:
            clusters[best_index].append(paper)
        else:
            clusters.append([paper])

    for paper in sorted((p for p in papers if p.embedding is None), key=order_key):
        target: int | None = None
        if neighbours[paper.paper_id]:
            most_cited = max(
                (papers_by_id[n] for n in neighbours[paper.paper_id]),
                key=lambda q: (cited_count[q.paper_id], degree[q.paper_id], q.citation_key),
            )
            index = cluster_of(most_cited.paper_id)
            if index is not None and len(clusters[index]) < max_size:
                target = index
        if target is None:
            with_room = [i for i, cluster in enumerate(clusters) if len(cluster) < max_size]
            if with_room:
                target = min(
                    with_room,
                    key=lambda i: (len(clusters[i]), clusters[i][0].citation_key),
                )
        if target is not None:
            clusters[target].append(paper)
        else:
            clusters.append([paper])

    return clusters
