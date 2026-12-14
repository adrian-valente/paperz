"""The periodic ``reference-search`` job (follow-up round 2026-12-14, reference resolution).

Raw citation edges (``cited_id IS NULL``) that the parse step left ``pending`` are searched here,
**in the background**, never in the parse step. The job works from the stored ``raw_*``
columns only — never from a re-parse:

- **Registration**: a Procrastinate task :data:`REFERENCE_SEARCH_TASK` on its own queue
  :data:`~paperz.queue.registry.REFERENCES_QUEUE`, periodic every minute
  (:data:`REFERENCE_SEARCH_CRON`), run by its own Procrastinate ``Worker`` (concurrency 1)
  started and stopped with the maintenance worker in :func:`paperz.worker.run`, so it never
  delays review builds. Each run holds a Postgres **session-level advisory lock**
  (:data:`REFERENCE_SEARCH_LOCK_KEY`, ``pg_try_advisory_lock``): when another worker process
  holds it, the run returns at once. With no pending edge, a run is one cheap query.
- **Budget per run**: about :data:`REFERENCE_SEARCH_TIME_BUDGET_S` seconds of wall time and
  :data:`REFERENCE_SEARCH_MAX_QUERIES` **real** source queries (cache hits are free; the
  identifier stages' S2 batches are outside the search budget). The clock is injectable
  (:func:`run_reference_search`'s ``now``), so tests never sleep. Each edge is committed as it is
  decided, so a stop keeps the progress.
- **Order**: edges of library papers first, the most recently added citing paper first, then the
  edge order. For each citing paper with pending edges, the run first does the identifier stage
  for its pending edges that carry an identifier (the edges S2 could not confirm at parse time,
  and every edge marked pending by migration 0023), then reclassifies web / not-searchable
  edges, then searches the rest.
- **Two searches per edge** (R3, "broad"): a pending edge with a plausible title is
  **title-searched** first (:func:`~paperz.pipeline.reference_resolution.search_title`: S2
  ``search/match``, Crossref only when S2 answered; ``SourceUnavailable`` from either stops the
  run, the edge stays ``pending``; a permanent ``SourceError`` counts as "no answer"). An edge
  with no plausible title, **or one whose title search ended without a confident match**, is then
  **key-matched** — collected over the whole run and sent to NCBI ECitMatch in batches
  (:func:`~paperz.pipeline.reference_resolution.match_edges_by_key`), the found PMIDs checked
  through one esummary batch, the misses to Crossref ``query.bibliographic`` one by one. Only when
  both ended without a match does the edge become ``no_match``. The acceptance rule
  (:func:`paperz.references.citation_match.accept`) decides — a score is never enough — and an
  accepted DOI/PMID goes through the identifier stage (one S2 batch per run for all accepted
  ids; an id S2 does not know still links), with the source (``pubmed`` / ``crossref``) recorded
  on the edge. Answers are cached under ``refsearch:`` keys, negatives included.
- **After linking**: the papers the run linked that still have ``metadata_fetched_at IS NULL`` go
  through :func:`~paperz.pipeline.steps.reference_metadata.fetch_papers_metadata`, best effort —
  a ``SourceUnavailable`` there leaves them for the backfill.
- **Event**: :class:`~paperz.contracts.events.ReferencesChanged` (``"paper.references"``) once per
  citing paper whose edges changed, published on the run's session like the other events.
- **Logs**: one summary line per run, including "linked by key (PubMed, Crossref)".

The same per-paper code runs synchronously in the
:mod:`paperz.devtools.resolve_references` devtool.
"""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

from procrastinate import App
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from paperz.contracts.domain import SourceName
from paperz.contracts.events import ReferencesChanged
from paperz.contracts.pipeline import EventPublisher
from paperz.contracts.repos import CacheRepo
from paperz.contracts.sources import ExternalIds, SourceClient, SourceUnavailable
from paperz.core.http import utcnow
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import build_pg_repos
from paperz.models.enums import ReferenceSearchStatus
from paperz.models.papers import Citation, Paper
from paperz.pipeline.dedup import find_existing
from paperz.pipeline.reference_resolution import (
    BudgetExhausted,
    CitationKey,
    SearchBudget,
    _resolved_by_cited,
    classify_raw_edge,
    edge_citation_key,
    edge_fields,
    edge_identifiers,
    edge_title,
    is_plausible_reference_title,
    link_citation_edge,
    match_edges_by_key,
    resolve_edges_by_identifiers,
    resolve_pairs_by_ids,
    search_title,
)
from paperz.pipeline.steps.reference_metadata import fetch_papers_metadata
from paperz.pipeline.upsert import upsert_paper
from paperz.queue.events import PgEventPublisher
from paperz.queue.registry import REFERENCES_QUEUE
from paperz.sources import build_sources

__all__ = [
    "MAX_SEARCH_ATTEMPTS",
    "REFERENCE_SEARCH_CRON",
    "REFERENCE_SEARCH_LOCK_KEY",
    "REFERENCE_SEARCH_MAX_QUERIES",
    "REFERENCE_SEARCH_TASK",
    "REFERENCE_SEARCH_TIME_BUDGET_S",
    "KeyEdge",
    "ReferenceSearchStats",
    "StopRun",
    "mark_library_raw_edges_pending",
    "process_citing_paper",
    "register_reference_search_tasks",
    "run_key_matches",
    "run_reference_search",
    "select_pending_edges",
]

logger = logging.getLogger("paperz.queue.reference_search")

#: Procrastinate task name of the periodic reference-search run.
REFERENCE_SEARCH_TASK = "reference-search"

#: Every minute.
REFERENCE_SEARCH_CRON = "* * * * *"

#: Wall-time budget of one run (seconds). Checked before every edge and every source query.
REFERENCE_SEARCH_TIME_BUDGET_S = 45.0

#: Real source queries (S2 match + Crossref) one run may issue; cache hits are free.
REFERENCE_SEARCH_MAX_QUERIES = 40

#: An edge searched this many times without a link becomes ``no_match`` for good.
MAX_SEARCH_ATTEMPTS = 5

#: Session-level advisory-lock key serializing whole runs across worker processes.
REFERENCE_SEARCH_LOCK_KEY = "paperz:reference-search"


class StopRun(Exception):
    """Internal: stop the whole run (source unavailable or budget exhausted); the current edge
    stays ``pending``."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class ReferenceSearchStats:
    """What one :func:`run_reference_search` run did (one summary log line per run)."""

    lock_held_elsewhere: bool = False
    """Another worker process held the advisory lock: the run returned at once."""
    papers: int = 0
    """Citing papers with pending edges visited."""
    edges: int = 0
    """Pending edges considered."""
    linked_by_id: int = 0
    """Linked by the identifier stage (local id or S2 batch; includes id stubs)."""
    linked_s2: int = 0
    """Linked by an S2 title-search match."""
    linked_crossref: int = 0
    """Linked by a Crossref title-search match."""
    linked_key_pubmed: int = 0
    """Linked by the citation-key match accepted on PubMed's own record (ECitMatch + esummary)."""
    linked_key_crossref: int = 0
    """Linked by the citation-key match accepted on a Crossref candidate."""
    merged_into_existing: int = 0
    no_match: int = 0
    web: int = 0
    not_searchable: int = 0
    pending_left: int = 0
    queries: int = 0
    """Real source queries issued (cache hits are free)."""
    stop_reason: str | None = None
    """Why the run stopped early: a source name (``s2``/``crossref``/``pubmed`` unavailable)
    or ``budget``."""
    metadata_fetched: int = 0
    """Linked papers whose metadata the post-run fetch filled."""
    linked_paper_ids: set[UUID] = field(default_factory=set)
    """Cited papers this run linked (for the metadata fetch)."""


@dataclass
class KeyEdge:
    """A pending edge collected for the run's citation-key match phase."""

    citing: Paper
    edge: Citation
    title_searched: bool
    """The title search already ran (and counted one attempt) for this edge in this run."""


async def select_pending_edges(session: AsyncSession) -> list[tuple[Citation, Paper]]:
    """All pending raw edges with their citing papers — one query. Order: edges of library
    papers first, the most recently added citing paper first, then the edge order."""
    rows = (
        await session.execute(
            select(Citation, Paper)
            .join(Paper, Paper.id == Citation.citing_id)
            .where(
                Citation.cited_id.is_(None),
                Citation.search_status == ReferenceSearchStatus.PENDING,
            )
            .order_by(
                Paper.in_library.desc(),
                Paper.created_at.desc(),
                Citation.created_at,
                Citation.id,
            )
        )
    ).all()
    return [(citation, paper) for citation, paper in rows]


async def mark_library_raw_edges_pending(
    session: AsyncSession, *, paper_id: UUID | None = None
) -> int:
    """Mark the raw edges of library papers whose ``search_status`` is NULL (stored before
    migration 0023, or never re-parsed since) ``pending``, so the job picks them up. Returns how
    many edges were marked. ``paper_id`` restricts the update to one citing paper (the devtool's
    ``--paper``)."""
    library = select(Paper.id).where(Paper.in_library.is_(True))
    if paper_id is not None:
        library = library.where(Paper.id == paper_id)
    result = await session.execute(
        update(Citation)
        .where(
            Citation.cited_id.is_(None),
            Citation.search_status.is_(None),
            Citation.citing_id.in_(library),
        )
        .values(search_status=ReferenceSearchStatus.PENDING)
    )
    await session.flush()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def process_citing_paper(
    session: AsyncSession,
    *,
    citing: Paper,
    edges: list[Citation],
    clients: Mapping[SourceName, SourceClient],
    cache: CacheRepo | None,
    publish: EventPublisher | None,
    budget: SearchBudget,
    now: Callable[[], datetime],
    stats: ReferenceSearchStats,
    key_edges: list[KeyEdge] | None = None,
) -> None:
    """Process one citing paper's pending raw ``edges``: the identifier stage for the edges
    that carry an identifier, then reclassification, then the search of the rest — the title
    search for edges with a plausible title, and (collected into ``key_edges``, matched later in
    one batch by :func:`run_key_matches`) the citation key of the edges without one, plus of the
    edges whose title search ended without a confident match. Each decided edge is committed at
    once; a citing paper whose edges changed gets one
    :class:`~paperz.contracts.events.ReferencesChanged` event.

    Raises :class:`StopRun` when a source is unavailable or the budget is exhausted — the
    caller stops the run; the current edge stays ``pending``.
    """
    # This function commits per decided edge; expired ORM objects would then lazy-load in async
    # context, so keep the session's objects fresh across those commits (the production
    # sessionmaker already sets expire_on_commit=False; restore the caller's value after).
    expire_on_commit = session.sync_session.expire_on_commit
    session.sync_session.expire_on_commit = False
    try:
        stats.papers += 1
        stats.edges += len(edges)
        changed = False
        s2 = clients.get(SourceName.S2)
        crossref = clients.get(SourceName.CROSSREF)
        # Capture the edge ids up front: an edge merged away by the identifier stage is deleted, and
        # its attributes must not be read afterwards.
        edge_ids = [edge.id for edge in edges]

        # 1. The identifier stage for the pending edges that carry an identifier.
        id_edges = [edge for edge in edges if not edge_identifiers(edge).is_empty()]
        decided: set[UUID] = set()
        if id_edges:
            id_stats = await resolve_edges_by_identifiers(
                session, citing=citing, edges=id_edges, clients=clients, now=now()
            )
            decided = id_stats.decided
            stats.linked_by_id += id_stats.linked
            stats.merged_into_existing += id_stats.merged_into_existing
            stats.linked_paper_ids |= id_stats.linked_cited_ids
            if id_stats.s2_unavailable:
                await session.commit()
                raise StopRun(SourceName.S2.value)
            if id_stats.decided:
                await session.commit()
                changed = True

        # 2. Reclassify the edges still raw (web / not-searchable); the rest stay pending.
        for edge_id, edge in zip(edge_ids, edges, strict=True):
            if edge_id in decided:
                continue
            status = classify_raw_edge(edge)
            if status is not ReferenceSearchStatus.PENDING:
                edge.search_status = status
                if status is ReferenceSearchStatus.WEB:
                    stats.web += 1
                else:
                    stats.not_searchable += 1
                await session.commit()
                changed = True

        # 3. Search the remaining pending edges: the title search when there is a plausible
        # title, else straight to the key match (collected for the run's batched phase).
        resolved_by_cited = await _resolved_by_cited(session, citing.id)
        for edge_id, edge in zip(edge_ids, edges, strict=True):
            if edge_id in decided or edge.cited_id is not None:
                continue
            if edge.search_status is not ReferenceSearchStatus.PENDING:
                continue
            if edge.search_attempts >= MAX_SEARCH_ATTEMPTS:
                # A poison edge: searched too often without a link — no_match for good, no query.
                edge.search_status = ReferenceSearchStatus.NO_MATCH
                edge.searched_at = now()
                await session.commit()
                stats.no_match += 1
                changed = True
                continue
            title = edge_title(edge)
            has_title = bool(title) and is_plausible_reference_title(title)
            key = None if has_title else edge_citation_key(edge)
            if not has_title:
                if key is None:
                    # No plausible title and no usable key (reached only when the
                    # reclassification above could not run): not searchable.
                    edge.search_status = ReferenceSearchStatus.NOT_SEARCHABLE
                    await session.commit()
                    stats.not_searchable += 1
                    changed = True
                    continue
                if key_edges is not None:
                    key_edges.append(KeyEdge(citing=citing, edge=edge, title_searched=False))
                continue
            try:
                fields = edge_fields(edge)
                candidate, source, answered = await search_title(
                    fields, s2=s2, crossref=crossref, cache=cache, budget=budget
                )
            except SourceUnavailable as exc:
                await session.commit()
                raise StopRun(exc.source.value) from exc
            except BudgetExhausted:
                await session.commit()
                raise StopRun("budget") from None
            edge.searched_at = now()
            edge.search_attempts += 1
            if not answered:
                # No source gave a definite answer (e.g. a permanent error): the attempt is
                # counted, but the edge stays pending — retried on the next run.
                await session.commit()
                changed = True
                continue
            cited: Paper | None = None
            if candidate is not None:
                cited = await find_existing(session, candidate)
                if cited is None:
                    result = await upsert_paper(session, candidate, discovered_from=citing.id)
                    cited = result.paper
            if cited is not None and cited.id != citing.id:
                outcome = await link_citation_edge(
                    session,
                    citing=citing,
                    edge=edge,
                    cited=cited,
                    source_used=source,
                    resolved_by_cited=resolved_by_cited,
                )
                if outcome == "linked":
                    stats.linked_paper_ids.add(cited.id)
                    if source == SourceName.S2.value:
                        stats.linked_s2 += 1
                    else:
                        stats.linked_crossref += 1
                elif outcome == "merged":
                    stats.merged_into_existing += 1
                changed = True
            elif key_edges is not None and edge_citation_key(edge) is not None:
                # The title search ended without a confident match: the key match gets a chance
                # (broad scope) before the edge becomes no_match.
                key_edges.append(KeyEdge(citing=citing, edge=edge, title_searched=True))
                await session.commit()
                changed = True
                continue
            else:
                # No match, or a self-match: no_match.
                edge.search_status = ReferenceSearchStatus.NO_MATCH
                stats.no_match += 1
                changed = True
            await session.commit()

        if changed and publish is not None:
            await publish(ReferencesChanged(paper_id=citing.id))
            await session.commit()
        session.sync_session.expire_on_commit = expire_on_commit
    finally:
        session.sync_session.expire_on_commit = expire_on_commit


async def run_key_matches(
    session: AsyncSession,
    *,
    key_edges: Sequence[KeyEdge],
    clients: Mapping[SourceName, SourceClient],
    cache: CacheRepo | None,
    publish: EventPublisher | None,
    budget: SearchBudget,
    now: Callable[[], datetime],
    stats: ReferenceSearchStats,
) -> None:
    """The run's citation-key match phase: the collected ``key_edges`` (title-less edges with a
    usable key, plus edges whose title search ended without a confident match) are matched in
    one batch — ECitMatch (batched) + the esummary record check, then Crossref one by one for the
    misses (:func:`~paperz.pipeline.reference_resolution.match_edges_by_key`). Accepted ids go
    through the identifier stage with **one S2 batch for all of them** and are linked with the
    source (``pubmed`` / ``crossref``) recorded on the edge; unmatched edges with a definite
    answer become ``no_match`` (attempt counted unless the title search already did). Each decided
    edge is committed at once; each citing paper whose edges changed gets one
    :class:`~paperz.contracts.events.ReferencesChanged` event.

    Raises :class:`StopRun` when a source is unavailable or the budget is exhausted — the current
    edge stays ``pending``.
    """
    expire_on_commit = session.sync_session.expire_on_commit
    session.sync_session.expire_on_commit = False
    try:
        items: list[tuple[Citation, CitationKey]] = []
        by_edge: dict[UUID, KeyEdge] = {}
        for key_edge in key_edges:
            edge = key_edge.edge
            if edge.cited_id is not None or edge.search_status is not ReferenceSearchStatus.PENDING:
                continue
            if edge.search_attempts >= MAX_SEARCH_ATTEMPTS and not key_edge.title_searched:
                # A poison edge: no query, no_match for good.
                edge.search_status = ReferenceSearchStatus.NO_MATCH
                edge.searched_at = now()
                await session.commit()
                stats.no_match += 1
                continue
            key = edge_citation_key(edge)
            if key is None:
                continue
            items.append((edge, key))
            by_edge[edge.id] = key_edge
        if not items:
            return
        edge_by_id = {edge.id: edge for edge, _key in items}
        pubmed = clients.get(SourceName.PUBMED)
        crossref = clients.get(SourceName.CROSSREF)
        try:
            matches, definite = await match_edges_by_key(
                items, pubmed=pubmed, crossref=crossref, cache=cache, budget=budget
            )
        except SourceUnavailable as exc:
            await session.commit()
            raise StopRun(exc.source.value) from exc
        except BudgetExhausted:
            await session.commit()
            raise StopRun("budget") from None

        changed_papers: set[UUID] = set()
        # Link the accepted matches through the identifier stage (one S2 batch for all ids).
        pairs: list[tuple[Paper, Citation, ExternalIds, str]] = [
            (
                by_edge[match.edge_id].citing,
                edge_by_id[match.edge_id],
                match.ids,
                match.source,
            )
            for match in matches.values()
        ]
        id_stats = None
        if pairs:
            id_stats = await resolve_pairs_by_ids(session, pairs=pairs, clients=clients, now=now())
            stats.linked_paper_ids |= id_stats.linked_cited_ids
            stats.linked_by_id += id_stats.linked
            stats.merged_into_existing += id_stats.merged_into_existing
            for match in matches.values():
                if match.edge_id in id_stats.self_skipped_ids:
                    continue  # a self-citation: not a link
                if match.edge_id not in id_stats.decided:
                    continue  # the identifier stage refused the link (contradicting written title)
                if match.source == SourceName.PUBMED.value:
                    stats.linked_key_pubmed += 1
                else:
                    stats.linked_key_crossref += 1
            if id_stats.s2_unavailable:
                await session.commit()
                raise StopRun(SourceName.S2.value)
            await session.commit()
            for citing, _edge, _ids, _source in pairs:
                changed_papers.add(citing.id)

        # The edges the key match did not link: a self-match or no match with a definite answer
        # -> no_match; no answer -> stays pending. The attempt is counted once per run (the
        # title search already counted it when it ran).
        for edge, _key in items:
            key_edge = by_edge[edge.id]
            if edge.id in matches:
                if id_stats is not None and edge.id in id_stats.decided:
                    if edge.id in id_stats.self_skipped_ids and (
                        edge.search_status is ReferenceSearchStatus.PENDING
                    ):
                        # A self-match: no_match, like the title path.
                        edge.search_status = ReferenceSearchStatus.NO_MATCH
                        stats.no_match += 1
                        if not key_edge.title_searched:
                            edge.searched_at = now()
                            edge.search_attempts += 1
                        await session.commit()
                        changed_papers.add(key_edge.citing.id)
                    continue  # linked, merged away, or handled above
                continue
            if not key_edge.title_searched:
                edge.searched_at = now()
                edge.search_attempts += 1
            if definite and edge.search_status is ReferenceSearchStatus.PENDING:
                edge.search_status = ReferenceSearchStatus.NO_MATCH
                stats.no_match += 1
            await session.commit()
            changed_papers.add(key_edge.citing.id)

        if changed_papers and publish is not None:
            for paper_id in sorted(changed_papers):
                await publish(ReferencesChanged(paper_id=paper_id))
            await session.commit()
        session.sync_session.expire_on_commit = expire_on_commit
    finally:
        session.sync_session.expire_on_commit = expire_on_commit


async def run_reference_search(
    session: AsyncSession,
    *,
    clients: Mapping[SourceName, SourceClient],
    cache: CacheRepo | None = None,
    publish: EventPublisher | None = None,
    now: Callable[[], datetime] = utcnow,
    time_budget_s: float | None = REFERENCE_SEARCH_TIME_BUDGET_S,
    max_queries: int = REFERENCE_SEARCH_MAX_QUERIES,
    acquire_lock: bool = True,
) -> ReferenceSearchStats:
    """One run of the ``reference-search`` job (see the module docstring). With ``acquire_lock``,
    takes the session-level advisory lock :data:`REFERENCE_SEARCH_LOCK_KEY` for the whole run and
    returns at once when another worker process holds it. ``now`` is the injectable clock; the
    run's time budget is ``time_budget_s`` (``None`` = no time budget) and its query budget is
    ``max_queries`` real source queries.

    The session must be bound to a single connection (the Procrastinate task binds it to one
    ``engine.connect()``), so the session-level lock survives the per-edge commits. Returns the
    run's stats; one summary line is logged.
    """
    stats = ReferenceSearchStats()
    locked = True
    # The run commits per decided edge (and the metadata fetch at the end); expired ORM objects
    # would then lazy-load in async context, so keep the session's objects fresh for the whole
    # run (the production sessionmaker already sets expire_on_commit=False; the caller's value
    # is restored afterwards).
    expire_on_commit = session.sync_session.expire_on_commit
    session.sync_session.expire_on_commit = False
    if acquire_lock:
        locked = bool(
            (
                await session.execute(
                    text("SELECT pg_try_advisory_lock(hashtext(:key))"),
                    {"key": REFERENCE_SEARCH_LOCK_KEY},
                )
            ).scalar()
        )
        if not locked:
            stats.lock_held_elsewhere = True
            logger.info("reference-search: another worker holds the lock; run skipped")
            return stats
    try:
        deadline = now() + timedelta(seconds=time_budget_s) if time_budget_s is not None else None
        budget = SearchBudget(max_queries=max_queries, deadline=deadline, now=now)
        rows = await select_pending_edges(session)
        by_paper: dict[UUID, tuple[Paper, list[Citation]]] = {}
        for edge, paper in rows:
            entry = by_paper.setdefault(paper.id, (paper, []))
            entry[1].append(edge)
        key_edges: list[KeyEdge] = []
        for _paper_id, (citing, edges) in by_paper.items():
            try:
                await process_citing_paper(
                    session,
                    citing=citing,
                    edges=edges,
                    clients=clients,
                    cache=cache,
                    publish=publish,
                    budget=budget,
                    now=now,
                    stats=stats,
                    key_edges=key_edges,
                )
            except StopRun as stop:
                stats.stop_reason = stop.reason
                break
        # The citation-key match phase: one batch over all the run's key-match edges (title-less
        # edges with a usable key, and edges whose title search ended without a confident
        # match), unless the run already stopped.
        if stats.stop_reason is None and key_edges:
            try:
                await run_key_matches(
                    session,
                    key_edges=key_edges,
                    clients=clients,
                    cache=cache,
                    publish=publish,
                    budget=budget,
                    now=now,
                    stats=stats,
                )
            except StopRun as stop:
                stats.stop_reason = stop.reason
        stats.queries = budget.queries
        stats.pending_left = len(await select_pending_edges(session))

        # After linking: metadata for the papers this run linked that never had it fetched.
        if stats.linked_paper_ids:
            papers = list(
                (
                    await session.execute(
                        select(Paper).where(
                            Paper.id.in_(stats.linked_paper_ids),
                            Paper.metadata_fetched_at.is_(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            if papers:
                try:
                    meta_stats = await fetch_papers_metadata(
                        session, papers, clients=clients, now=now()
                    )
                    stats.metadata_fetched = meta_stats.fetched
                    await session.commit()
                except SourceUnavailable:
                    # Leaves them for the backfill; nothing was marked (the fetch raises before
                    # stamping), so only the current partial transaction is discarded.
                    await session.rollback()
                    logger.info(
                        "reference-search: metadata fetch deferred (source unavailable); "
                        "%d linked paper(s) left for the backfill",
                        len(papers),
                    )
        logger.info(
            "reference-search run: %d paper(s), %d edge(s): %d linked by id, %d by S2, %d by "
            "Crossref, linked by key (PubMed %d, Crossref %d), %d merged, %d no_match, %d web, "
            "%d not_searchable, %d pending left, %d queries%s%s",
            stats.papers,
            stats.edges,
            stats.linked_by_id,
            stats.linked_s2,
            stats.linked_crossref,
            stats.linked_key_pubmed,
            stats.linked_key_crossref,
            stats.merged_into_existing,
            stats.no_match,
            stats.web,
            stats.not_searchable,
            stats.pending_left,
            stats.queries,
            f", stopped: {stats.stop_reason}" if stats.stop_reason else "",
            f", {stats.metadata_fetched} metadata fetched" if stats.metadata_fetched else "",
        )
        return stats
    finally:
        if acquire_lock and locked:
            await session.execute(
                text("SELECT pg_advisory_unlock(hashtext(:key))"),
                {"key": REFERENCE_SEARCH_LOCK_KEY},
            )
        session.sync_session.expire_on_commit = expire_on_commit


def register_reference_search_tasks(
    app: App,
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    engine: AsyncEngine | None = None,
    settings: Settings | None = None,
    clients: Mapping[SourceName, SourceClient] | None = None,
    cache: CacheRepo | None = None,
) -> None:
    """Register the periodic ``reference-search`` task on ``app`` (queue
    :data:`~paperz.queue.registry.REFERENCES_QUEUE`, cron :data:`REFERENCE_SEARCH_CRON`).

    The task body runs :func:`run_reference_search` on a session bound to **one dedicated
    connection** (``engine``, or the sessionmaker's bind when it is an engine), so the run's
    session-level advisory lock survives the per-edge commits. Source clients and the cache repo
    come from the arguments (the worker builds them once and shares them with the pipeline
    steps) or are built here from ``settings``.
    """
    settings = settings if settings is not None else get_settings()
    if clients is None or cache is None:
        cache_repo, rate_limiter, breaker = build_pg_repos(sessionmaker)
        built = build_sources(
            settings, cache=cache_repo, rate_limiter=rate_limiter, breaker=breaker
        )
        if clients is None:
            clients = {client.name: client for client in built.all_clients()}
        if cache is None:
            cache = cache_repo
    if engine is None:
        bind = sessionmaker.kw.get("bind")
        if isinstance(bind, AsyncEngine):
            engine = bind

    @app.periodic(cron=REFERENCE_SEARCH_CRON)
    @app.task(queue=REFERENCES_QUEUE, name=REFERENCE_SEARCH_TASK)
    async def reference_search(timestamp: int) -> None:
        assert engine is not None, (
            "the reference-search task needs an engine to bind one connection"
        )
        async with engine.connect() as conn:
            session = AsyncSession(bind=conn, expire_on_commit=False)
            try:
                await run_reference_search(
                    session,
                    clients=clients,
                    cache=cache,
                    publish=PgEventPublisher(session),
                )
            finally:
                await session.close()
