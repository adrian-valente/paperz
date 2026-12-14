"""The periodic ``reference-search`` job (follow-up round 2026-12-14, reference resolution).

Raw citation edges (``cited_id IS NULL``) that the parse step left ``pending`` are title-searched
here, **in the background**, never in the parse step. The job works from the stored ``raw_*``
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
  identifier stage's S2 batch is outside the search budget). The clock is injectable
  (:func:`run_reference_search`'s ``now``), so tests never sleep. Each edge is committed as it is
  decided, so a stop keeps the progress.
- **Order**: edges of library papers first, the most recently added citing paper first, then the
  edge order. For each citing paper with pending edges, the run first does the identifier stage
  for its pending edges that carry an identifier (the edges S2 could not confirm at parse time,
  and every edge marked pending by migration 0023), then reclassifies web / not-searchable
  edges, then title-searches the rest.
- **Title search** (:func:`~paperz.pipeline.reference_resolution.search_title`): S2
  ``search/match`` first; Crossref **only when S2 answered** with no confident match. S2
  ``SourceUnavailable`` stops the run (the edge stays ``pending``, no Crossref call is made);
  Crossref ``SourceUnavailable`` stops the run as well (S2's answer is already cached). A
  permanent ``SourceError`` counts as "no answer from that source". The confident-match rule and
  the ``refsearch:`` cache (including negative results) are unchanged. A match links with the
  same rules as the identifier stage; a self-match or no match gives ``no_match``.
  ``searched_at`` and ``search_attempts`` are updated; an edge whose ``search_attempts`` reaches
  :data:`MAX_SEARCH_ATTEMPTS` becomes ``no_match``, so a poison edge cannot loop.
- **After linking**: the papers the run linked that still have ``metadata_fetched_at IS NULL`` go
  through :func:`~paperz.pipeline.steps.reference_metadata.fetch_papers_metadata`, best effort —
  a ``SourceUnavailable`` there leaves them for the backfill.
- **Event**: :class:`~paperz.contracts.events.ReferencesChanged` (``"paper.references"``) once per
  citing paper whose edges changed, published on the run's session like the other events.
- **Logs**: one summary line per run.

The same per-paper code runs synchronously in the
:mod:`paperz.devtools.resolve_references` devtool.
"""

import logging
from collections.abc import Callable, Mapping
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
from paperz.contracts.sources import SourceClient, SourceUnavailable
from paperz.core.http import utcnow
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import build_pg_repos
from paperz.models.enums import ReferenceSearchStatus
from paperz.models.papers import Citation, Paper
from paperz.pipeline.dedup import find_existing
from paperz.pipeline.reference_resolution import (
    BudgetExhausted,
    SearchBudget,
    _resolved_by_cited,
    classify_raw_edge,
    edge_fields,
    edge_identifiers,
    link_citation_edge,
    resolve_edges_by_identifiers,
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
    "ReferenceSearchStats",
    "StopRun",
    "mark_library_raw_edges_pending",
    "process_citing_paper",
    "register_reference_search_tasks",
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
    merged_into_existing: int = 0
    no_match: int = 0
    web: int = 0
    not_searchable: int = 0
    pending_left: int = 0
    queries: int = 0
    """Real source queries issued (cache hits are free)."""
    stop_reason: str | None = None
    """Why the run stopped early: a source name (``s2``/``crossref`` unavailable) or ``budget``."""
    metadata_fetched: int = 0
    """Linked papers whose metadata the post-run fetch filled."""
    linked_paper_ids: set[UUID] = field(default_factory=set)
    """Cited papers this run linked (for the metadata fetch)."""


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
) -> None:
    """Process one citing paper's pending raw ``edges``: the identifier stage for the edges
    that carry an identifier, then reclassification, then the title search of the rest. Each
    decided edge is committed at once; a citing paper whose edges changed gets one
    :class:`~paperz.contracts.events.ReferencesChanged` event.

    Raises :class:`StopRun` when S2 (identifier batch or title search) is unavailable or the
    budget is exhausted — the caller stops the run; the current edge stays ``pending``.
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

        # 3. Title-search the remaining pending edges.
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
                )
            except StopRun as stop:
                stats.stop_reason = stop.reason
                break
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
            "Crossref, %d merged, %d no_match, %d web, %d not_searchable, %d pending left, %d "
            "queries%s%s",
            stats.papers,
            stats.edges,
            stats.linked_by_id,
            stats.linked_s2,
            stats.linked_crossref,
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
