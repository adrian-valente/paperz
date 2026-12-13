"""The ``references`` pipeline step (sprint 6, library model; design §5, §6.6 as superseded).

The library paper being processed gets its **linked references** their metadata and abstract —
nothing else: no PDF, no GROBID, no LLM, and never a queue item for a reference. The step
selects the paper's ``citations.cited_id`` rows whose cited paper is **not in the library** and
has ``metadata_fetched_at IS NULL``, then fetches them with :func:`fetch_papers_metadata`:

1. **Semantic Scholar batch** — one identifier per paper (the highest-priority one), one
   ``get_papers`` call over all of them; the client chunks to its batch size (at most 500 ids per
   request) and serves whatever is already in the per-identifier cache without HTTP. Every
   returned record is persisted through :func:`~paperz.pipeline.upsert.upsert_paper`, which fills
   only empty fields, records ``field_sources``, and merges duplicates when the response reveals
   that two rows are the same paper (the citation edges are repointed by the merge). A
   **permanent** S2 error is logged and skipped; :class:`SourceUnavailable` propagates so the
   runner defers the item exactly like ``resolve`` does (never failing the paper).
2. **Abstract fallbacks** for the papers still missing an abstract: one PubMed batch over those
   with a PMID, then DOI lookups — Crossref first, then **DataCite for the DOIs Crossref did not
   know** — **at most :data:`CROSSREF_MAX_PER_PAPER` DOI lookups per citing paper in total**
   (``crossref_cap`` of :func:`fetch_papers_metadata`; one shared cap for both DOI sources).
3. ``metadata_fetched_at = now()`` on **every** paper attempted, whether or not anything was
   found. Papers not attempted keep NULL (a deferred run rolls the step back, so nothing is
   marked).

A library paper parked in ``needs_pdf`` never reaches this step (the pipeline parks at
``pdf_search``), so :func:`paperz.pipeline.steps.build_steps` wires the same fetch into the
``pdf_search`` park path (the ``on_needs_pdf`` hook) — best-effort there and never blocking the
park. The backfill devtool (:mod:`paperz.devtools.backfill_reference_metadata`) runs the same
fetch over every reference that never had its metadata fetched.

The step runs inside the runner's per-step transaction and never commits.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.contracts.pipeline import StepContext, StepName, StepResult
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    SourceClient,
    SourceError,
    SourcePaper,
    SourceUnavailable,
)
from paperz.models.papers import Citation, Paper
from paperz.pipeline.upsert import upsert_paper

__all__ = [
    "CROSSREF_MAX_PER_PAPER",
    "ReferenceMetadataStats",
    "ReferenceMetadataStep",
    "fetch_papers_metadata",
    "fetch_reference_metadata",
]

logger = logging.getLogger(__name__)

#: At most this many DOI lookups (Crossref, then DataCite for the DOIs Crossref does not know)
#: per citing paper — a cap so one paper with hundreds of references the S2 batch did not cover
#: cannot turn into hundreds of calls. One shared cap for both DOI sources.
CROSSREF_MAX_PER_PAPER = 20

#: The metadata fields compared for the change stats (and the fill-only upsert surface).
_TRACKED_FIELDS = ("title", "abstract", "year", "venue", "publication_date")


def _ids_of(paper: Paper) -> ExternalIds:
    return ExternalIds(
        doi=paper.doi,
        arxiv_id=paper.arxiv_id,
        s2_id=paper.s2_id,
        pmid=paper.pmid,
        pmcid=paper.pmcid,
    )


@dataclass
class ReferenceMetadataStats:
    """What one metadata fetch did (the backfill devtool reports these)."""

    candidates: int = 0
    """Papers selected for the fetch (not in the library, ``metadata_fetched_at`` NULL)."""
    fetched: int = 0
    """Papers at least one source returned a record for."""
    abstracts_filled: int = 0
    field_updates: int = 0
    merged: int = 0
    """Fetched papers merged away by a dedup merge during the upserts."""
    failed: int = 0
    """Papers no source answered at all."""
    details: list[str] = field(default_factory=list)


async def _reload(session: AsyncSession, paper_ids: set[UUID]) -> list[Paper]:
    """The still-existing rows of ``paper_ids`` (an upsert may have merged some away)."""
    if not paper_ids:
        return []
    return list(
        (await session.execute(select(Paper).where(Paper.id.in_(paper_ids)))).scalars().all()
    )


async def fetch_papers_metadata(
    session: AsyncSession,
    papers: list[Paper],
    *,
    clients: Mapping[SourceName, SourceClient] | None,
    now: datetime | None = None,
    crossref_cap: int = CROSSREF_MAX_PER_PAPER,
) -> ReferenceMetadataStats:
    """Fetch metadata + abstract for ``papers`` (see the module docstring). Runs in the caller's
    transaction; never enqueues anything.

    :class:`SourceUnavailable` propagates (the runner defers the item without consuming an
    attempt); other :class:`SourceError` are logged and treated as "no record". ``now`` is
    injectable for tests; ``crossref_cap`` bounds the Crossref lookups of this call.
    """
    stats = ReferenceMetadataStats(candidates=len(papers))
    clients = clients or {}
    if not papers:
        return stats
    stamp = now or datetime.now(UTC)
    before = {p.id: tuple(getattr(p, f) for f in _TRACKED_FIELDS) for p in papers}
    paper_ids = {p.id for p in papers}
    found: set[UUID] = set()

    # 1. S2 batch: one identifier per paper (highest priority), chunked and cached by the client.
    identifiers: list[Identifier] = []
    by_identifier: list[Paper] = []
    seen: set[str] = set()
    for paper in papers:
        ids = _ids_of(paper).identifiers()
        if not ids:
            continue
        identifier = ids[0]
        if str(identifier) in seen:
            continue
        seen.add(str(identifier))
        identifiers.append(identifier)
        by_identifier.append(paper)
    s2 = clients.get(SourceName.S2)
    if s2 is not None and identifiers:
        try:
            batch = await s2.get_papers(identifiers)
        except SourceUnavailable:
            raise  # transient: the runner defers the item without consuming an attempt
        except SourceError as exc:
            logger.warning(
                "references: S2 batch lookup for %d papers failed permanently (%s); "
                "continuing with the other sources",
                len(identifiers),
                exc,
            )
            batch = [None] * len(identifiers)
        for paper, record in zip(by_identifier, batch, strict=True):
            if record is not None:
                found.add(paper.id)
                stats.fetched += 1
                await upsert_paper(session, record)

    # Mark every attempted paper, found or not.
    for paper in papers:
        paper.metadata_fetched_at = stamp
    await session.flush()

    # 2. Abstract fallbacks for the attempted papers still missing an abstract.
    survivors = await _reload(session, paper_ids)
    missing = [p for p in survivors if not p.abstract]

    pubmed = clients.get(SourceName.PUBMED)
    pmid_papers = [p for p in missing if p.pmid]
    if pubmed is not None and pmid_papers:
        pmid_identifiers = [Identifier(kind=IdKind.PMID, value=p.pmid) for p in pmid_papers]
        try:
            batch = await pubmed.get_papers(pmid_identifiers)
        except SourceUnavailable:
            raise
        except SourceError as exc:
            logger.warning(
                "references: PubMed batch for %d papers failed (%s)", len(pmid_papers), exc
            )
            batch = [None] * len(pmid_identifiers)
        for paper, record in zip(pmid_papers, batch, strict=True):
            if record is not None:
                found.add(paper.id)
                stats.fetched += 1
                await upsert_paper(session, record)

    crossref = clients.get(SourceName.CROSSREF)
    datacite = clients.get(SourceName.DATACITE)
    if crossref is not None or datacite is not None:
        await session.flush()
        # One shared cap bounds the DOI lookups of this call: Crossref first, then DataCite for
        # the DOIs Crossref did not return a record for (DataCite knows repositories/preprint
        # servers that Crossref does not index).
        doi_papers = [p for p in await _reload(session, paper_ids) if not p.abstract and p.doi][
            :crossref_cap
        ]
        for paper in doi_papers:
            identifier = Identifier(kind=IdKind.DOI, value=paper.doi)
            doi_record: SourcePaper | None = None
            if crossref is not None:
                try:
                    doi_record = await crossref.get_paper(identifier)
                except SourceUnavailable:
                    raise
                except SourceError as exc:
                    logger.warning(
                        "references: Crossref lookup of DOI %s failed (%s)", paper.doi, exc
                    )
            if doi_record is None and datacite is not None:
                try:
                    doi_record = await datacite.get_paper(identifier)
                except SourceUnavailable:
                    raise
                except SourceError as exc:
                    logger.warning(
                        "references: DataCite lookup of DOI %s failed (%s)", paper.doi, exc
                    )
            if doi_record is not None:
                found.add(paper.id)
                stats.fetched += 1
                await upsert_paper(session, doi_record)

    # Stats over the surviving papers: what the upserts changed.
    await session.flush()
    final = await _reload(session, paper_ids)
    stats.merged = len(paper_ids - {paper.id for paper in final})
    for paper in final:
        old = before.get(paper.id)
        if old is None:
            continue
        new = tuple(getattr(paper, f) for f in _TRACKED_FIELDS)
        if old != new:
            stats.field_updates += 1
            if not old[1] and new[1]:
                stats.abstracts_filled += 1
    stats.failed = len(paper_ids) - len(found)
    return stats


async def _linked_references(session: AsyncSession, citing_id: UUID) -> list[Paper]:
    """The citing paper's linked references that still need their metadata: resolved edges whose
    cited paper is not in the library and was never attempted."""
    return list(
        (
            await session.execute(
                select(Paper)
                .join(Citation, Citation.cited_id == Paper.id)
                .where(
                    Citation.citing_id == citing_id,
                    Paper.in_library.is_(False),
                    Paper.metadata_fetched_at.is_(None),
                )
                .order_by(Paper.created_at, Paper.id)
            )
        )
        .scalars()
        .all()
    )


async def fetch_reference_metadata(
    session: AsyncSession,
    citing_id: UUID,
    *,
    clients: Mapping[SourceName, SourceClient] | None,
    now: datetime | None = None,
) -> ReferenceMetadataStats:
    """Fetch metadata + abstract for ``citing_id``'s linked references that lack them (see the
    module docstring) — the ``references`` step's work for one library paper."""
    papers = await _linked_references(session, citing_id)
    return await fetch_papers_metadata(session, papers, clients=clients, now=now)


class ReferenceMetadataStep:
    """The ``references`` step: metadata + abstract for the paper's linked references."""

    name = StepName.REFERENCES

    def __init__(self, *, clients: Mapping[SourceName, SourceClient] | None = None) -> None:
        self._clients = clients

    async def run(self, ctx: StepContext) -> StepResult:
        session = ctx.session
        paper = await session.get(Paper, ctx.paper_id)
        if paper is None:
            raise LookupError(f"paper {ctx.paper_id} not found")
        await fetch_reference_metadata(session, paper.id, clients=self._clients)
        return StepResult.proceed()
