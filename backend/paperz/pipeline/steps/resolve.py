"""The ``resolve`` pipeline step (design §5, §6.1-§6.2, §17 Q6).

For the paper of the current queue item, ``resolve``:

1. collects the paper's external identifiers. A **URL-only** paper (a placeholder: no
   external ids, just a ``landing_url`` artifact) is resolved first through
   :func:`~paperz.pipeline.resolve_url.resolve_landing_page`. Before any page fetch, the URL
   itself is mined for the identifier: a DOI embedded in the path or a ``doi=`` query
   parameter, a ``nature.com/articles/<id>`` URL, or an Elsevier PII (``cell.com`` /
   ``sciencedirect.com`` / ...) looked up in Crossref by ``alternative-id`` — publisher pages
   behind bot protection (403 + ``cf-mitigated: challenge``) never need to be fetched. When the
   page *is* fetched, its ``citation_*`` meta tags are read, then — still no identifier — the
   page's own DOI from a BibTeX entry or a JSON-LD block on the page
   (:func:`~paperz.pipeline.resolve_url.page_own_doi`), and — when the page blocks automated
   access (401/403/429 or a bot-challenge page) or yields no identifier — a Crossref
   bibliographic search over the title words of the URL slug runs. When nothing yields an
   identifier, the paper is filled from the **page's own metadata**
   (:class:`~paperz.pipeline.resolve_url.PageMetadata`, source ``landing_page``) when it carries
   a title and at least one author, and the step fails with a permanent, user-facing
   :class:`~paperz.pipeline.base.PermanentStepError` otherwise (a refused page with no
   confident title match fails the same way — retrying a 403 cannot help).
2. gathers metadata: Semantic Scholar is primary — **one batch call** over all the paper's ids,
   with the ``references.*`` sub-fields requested so the reference list comes embedded in the
   same response (no separate ``/references`` call). A **permanent** S2 error (not
   ``SourceUnavailable``) for the seed paper is logged and does not fail the step: the fill-ins
   below still run. Fill-ins from the clients that support
   the ids the paper has — Crossref for DOIs (bioRxiv first for ``10.1101/`` DOIs), **DataCite
   after Crossref for DOIs** (only when Crossref left fields missing too, so no extra call for
   the usual papers), arXiv for arXiv ids, PubMed for PMID/PMCID (design §6.2, §17 Q6) — are
   called **only for fields still missing** after the S2 record was applied (e.g. the
   abstract), not unconditionally. Each
   record is applied with :func:`~paperz.pipeline.upsert.upsert_paper`, which fills only empty
   fields (a ``landing_page`` value is the one thing a later catalogue record may overwrite) and
   may merge a duplicate discovered now that more ids are known — after a merge the
   canonical (surviving) paper row is used for everything below. When **no** source returned a
   record for the paper's identifier, a URL-resolved paper is filled from its page's own
   metadata instead (source ``landing_page``, the DOI kept on the row).
3. stores the reference list as ``citations`` rows, taken from the S2 batch record's embedded
   references; ``GET /paper/{id}/references`` is only used as a fallback when the embedded list
   was absent. Embedded references carry no citation ``contexts``/``intents`` (those only exist
   on the ``/references`` endpoint; GROBID supplies contexts) — the ``contexts`` column
   is kept and stores what is available. A reference with a resolvable id becomes (or matches) a
   stub paper via ``upsert_paper`` (metadata from the reference only, status ``unprocessed``,
   ``in_library = false``, ``discovered_from`` = this paper — a reference is never enqueued or
   processed); a reference without one
   keeps ``raw_reference`` and ``cited_id = NULL`` — and also stores its structured fields
   (``raw_title`` / ``raw_year`` / ``raw_authors``), so the API can show a title for the
   unresolved reference — unless its title fails the plausibility
   heuristic (:func:`~paperz.pipeline.reference_resolution.is_plausible_reference_title`), in
   which case it is S2 junk (a sentence fragment of the citing paper stored as a "reference") and
   is not stored at all; entries with ids are never dropped. ``sources`` are kept per source.
   Running resolve twice must not duplicate citations, so existing edges are matched (by
   ``cited_id``, resp. ``raw_reference``) and only merged — into whichever ``contexts`` shape the
   edge already carries (the legacy dict, or the canonical list the parse step writes; see
   :func:`_merge_contexts`). Raw references left here are staged by the parse step (identifier
   links, web classification) and searched by the background ``reference-search`` job
   (:mod:`paperz.pipeline.reference_resolution`, :mod:`paperz.queue.reference_search`).

:class:`~paperz.contracts.sources.SourceUnavailable` propagates: the runner defers the item
(design §6.7) instead of failing it.

The step runs inside the runner's per-step transaction and never commits.
"""

import logging
from collections.abc import Mapping
from typing import Any, cast
from uuid import UUID

from sqlalchemy import func, literal, select
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ArtifactKind, SourceName
from paperz.contracts.pipeline import StepContext, StepName, StepResult
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    SourceAuthor,
    SourceClient,
    SourceError,
    SourcePaper,
    SourceRef,
    SourceUnavailable,
    UnresolvedUrl,
)
from paperz.core.settings import Settings
from paperz.models.enums import artifact_kind, source_name
from paperz.models.papers import Artifact, Citation, Paper, PaperAuthor
from paperz.models.queue import QueueItem
from paperz.pipeline.base import PermanentStepError
from paperz.pipeline.citation_keys import ensure_citation_key
from paperz.pipeline.dedup import ID_COLUMNS
from paperz.pipeline.reference_resolution import is_plausible_reference_title
from paperz.pipeline.references import display_authors
from paperz.pipeline.resolve_url import (
    AlternativeIdSearcher,
    BibliographicSearcher,
    PageMetadata,
    resolve_landing_page,
)
from paperz.pipeline.upsert import merge_papers, upsert_paper
from paperz.references.identifiers import sanitize_external_ids

__all__ = ["ResolveStep", "fillin_targets"]

logger = logging.getLogger(__name__)

#: bioRxiv/medRxiv DOIs — their own client comes before Crossref (design §17 Q6).
BIORXIV_DOI_PREFIX = "10.1101/"

#: Fill-in metadata sources per identifier kind (design §6.2). S2 itself is the primary source
#: and Unpaywall is PDF-only, so neither appears here. DataCite comes **after** Crossref for a
#: DOI: it is only asked when Semantic Scholar and Crossref both left fields missing (no extra
#: call for the usual papers).
_FILLIN_BY_KIND: dict[IdKind, tuple[SourceName, ...]] = {
    IdKind.DOI: (SourceName.CROSSREF, SourceName.DATACITE),
    IdKind.ARXIV: (SourceName.ARXIV,),
    IdKind.S2: (),
    IdKind.PMID: (SourceName.PUBMED,),
    IdKind.PMCID: (SourceName.PUBMED,),
}

#: The fields each fill-in source can supply (used to skip fill-ins whose fields are all present).
_FILLIN_FIELDS: dict[SourceName, frozenset[str]] = {
    SourceName.CROSSREF: frozenset(
        {"title", "authors", "year", "venue", "abstract", "landing_url"}
    ),
    SourceName.DATACITE: frozenset(
        {"title", "authors", "year", "venue", "abstract", "landing_url"}
    ),
    SourceName.ARXIV: frozenset({"title", "authors", "year", "abstract", "landing_url"}),
    SourceName.BIORXIV: frozenset({"title", "authors", "year", "abstract", "landing_url"}),
    SourceName.PUBMED: frozenset({"title", "authors", "year", "venue", "abstract", "landing_url"}),
}

#: The source a bare identifier is attributed to when no source returned any metadata.
_ID_SOURCE: dict[IdKind, SourceName] = {
    IdKind.DOI: SourceName.CROSSREF,
    IdKind.ARXIV: SourceName.ARXIV,
    IdKind.S2: SourceName.S2,
    IdKind.PMID: SourceName.PUBMED,
    IdKind.PMCID: SourceName.PUBMED,
}


def fillin_targets(ids: ExternalIds) -> list[tuple[SourceName, Identifier]]:
    """The (client, identifier) fill-in lookups for the ids a paper has, in priority order.

    One lookup per supporting client (first identifier that client supports wins); a
    ``10.1101/`` DOI tries bioRxiv before Crossref (design §17 Q6).
    """
    targets: list[tuple[SourceName, Identifier]] = []
    seen: set[SourceName] = set()
    for identifier in ids.identifiers():  # DOI, arXiv, S2, PMID, PMCID order
        names = list(_FILLIN_BY_KIND[identifier.kind])
        if identifier.kind == IdKind.DOI and identifier.value.startswith(BIORXIV_DOI_PREFIX):
            names = [SourceName.BIORXIV, *names]
        for name in names:
            if name in seen:
                continue
            seen.add(name)
            targets.append((name, identifier))
    return targets


def _ids_of(paper: Paper) -> ExternalIds:
    return ExternalIds(
        doi=paper.doi,
        arxiv_id=paper.arxiv_id,
        s2_id=paper.s2_id,
        pmid=paper.pmid,
        pmcid=paper.pmcid,
    )


def _landing_page_record(
    page_metadata: PageMetadata | None, *, ids: ExternalIds, landing_url: str | None
) -> SourcePaper | None:
    """The :class:`SourcePaper` built from a landing page's own meta tags
    (:class:`~paperz.pipeline.resolve_url.PageMetadata`), attributed to
    :attr:`SourceName.LANDING_PAGE` — the lowest-precedence source, so it never overwrites a
    catalogue value or a human edit. ``None`` when the page carries no title."""
    if page_metadata is None or not page_metadata.title:
        return None
    return SourcePaper(
        source=SourceName.LANDING_PAGE,
        ids=ids,
        title=page_metadata.title,
        authors=[SourceAuthor(name=name) for name in page_metadata.authors],
        year=page_metadata.publication_date.year if page_metadata.publication_date else None,
        publication_date=page_metadata.publication_date,
        venue=page_metadata.venue,
        abstract=page_metadata.abstract,
        landing_url=landing_url,
    )


async def _store_page_pdf_candidate(
    session: AsyncSession, paper_id: UUID, page_metadata: PageMetadata | None
) -> None:
    """Keep the page's ``citation_pdf_url`` as an ``other`` artifact sourced ``landing_page``,
    so the ``pdf_search`` step can try it as a PDF candidate (and the paper page can link it).
    Inserted at most once per (paper, url)."""
    if page_metadata is None or not page_metadata.pdf_url:
        return
    columns = [
        Artifact.id,
        Artifact.paper_id,
        Artifact.kind,
        Artifact.url,
        Artifact.source,
        Artifact.label,
        Artifact.created_at,
        Artifact.updated_at,
    ]
    values = select(
        func.gen_random_uuid(),
        literal(paper_id, type_=PG_UUID(as_uuid=True)),
        literal(ArtifactKind.OTHER, type_=artifact_kind),
        literal(page_metadata.pdf_url),
        literal(SourceName.LANDING_PAGE, type_=source_name),
        literal("Landing-page PDF"),
        func.now(),
        func.now(),
    ).where(
        ~select(Artifact.id)
        .where(
            Artifact.paper_id == paper_id,
            Artifact.kind == ArtifactKind.OTHER,
            Artifact.url == page_metadata.pdf_url,
        )
        .exists()
    )
    await session.execute(pg_insert(Artifact).from_select(columns, values))


def _embedded_refs_usable(record: SourcePaper) -> bool:
    """Whether an S2 record's embedded reference list can be stored directly. ``False`` when the
    list is absent/empty (an elided ``"references": null`` parses as ``[]`` and is
    indistinguishable here) or clearly truncated (``len(refs) < referenceCount``) — in both cases
    the step falls back to ``get_references`` (the ``/references`` endpoint), which serves a cached
    list without HTTP when the entry is full."""
    refs = record.references
    if not refs:
        return False
    truncated = record.reference_count is not None and len(refs) < record.reference_count
    return not truncated


async def _landing_url(session: AsyncSession, paper_id: UUID) -> str | None:
    row = (
        await session.execute(
            select(Artifact.url)
            .where(Artifact.paper_id == paper_id, Artifact.kind == ArtifactKind.LANDING_URL)
            .order_by(Artifact.created_at)
            .limit(1)
        )
    ).scalar_one_or_none()
    return row


async def _claim_identifier(session: AsyncSession, paper: Paper, identifier: Identifier) -> Paper:
    """Set ``identifier`` on ``paper``'s row (the URL-only placeholder has no ids yet), merging
    away any other paper that already owns the id. Mirrors the id-claim logic of
    :func:`~paperz.pipeline.upsert.upsert_paper` (savepoint + re-read on the unique-index race).
    """
    paper_id = paper.id
    column = ID_COLUMNS[identifier.kind]
    owner = (
        await session.execute(
            select(Paper).where(getattr(Paper, column) == identifier.value, Paper.id != paper_id)
        )
    ).scalar_one_or_none()
    if owner is not None:
        return await merge_papers(session, keep=paper_id, drop=owner)
    await session.flush()  # keep the savepoint scoped to the id write
    try:
        async with session.begin_nested():
            setattr(paper, column, identifier.value)
            await session.flush()
    except IntegrityError:
        # Raced with a concurrent insert of the same id: the owner is now visible.
        setattr(paper, column, None)
        owner = (
            await session.execute(
                select(Paper).where(
                    getattr(Paper, column) == identifier.value, Paper.id != paper_id
                )
            )
        ).scalar_one_or_none()
        if owner is None:
            raise
        return await merge_papers(session, keep=paper_id, drop=owner)
    field_sources: dict[str, SourceName] = dict(paper.field_sources or {})
    field_sources[column] = SourceName.REGEX_EXTRACTED
    paper.field_sources = field_sources
    await session.flush()
    return paper


def _contexts(source: SourceName, ref: SourceRef) -> dict[str, Any]:
    """The per-source ``citations.contexts`` payload: S2 citation contexts and intents."""
    entry: dict[str, Any] = {"contexts": list(ref.contexts), "intents": list(ref.intents)}
    if ref.is_influential is not None:
        entry["is_influential"] = ref.is_influential
    return {source.value: entry}


def _merge_contexts(edge: Citation, source: SourceName, ref: SourceRef) -> None:
    """Merge one source's contexts/intents into an existing edge's ``contexts`` jsonb.

    Both shapes are accepted (``paperz.models.papers.Citation`` documents the canonical
    list; an earlier version wrote a dict):

    - **list** (canonical, written by the parse step): the new source's context sentences are
      appended as elements ``{"sentence", "section_kind": None, "page": None, "source": source,
      "intents": [...], ...}``, deduplicated by sentence against the existing elements — the
      existing elements (e.g. GROBID mentions) are kept untouched;
    - **dict** (legacy ``{source: {"contexts": [...], "intents": [...]}}``): merged
      in place as before.
    """
    raw = edge.contexts
    if isinstance(raw, list):
        elements: list[Any] = [dict(e) if isinstance(e, dict) else e for e in raw]
        seen = {
            e["sentence"]
            for e in elements
            if isinstance(e, dict) and isinstance(e.get("sentence"), str)
        }
        for sentence in ref.contexts:
            if not sentence or sentence in seen:
                continue
            seen.add(sentence)
            element: dict[str, Any] = {
                "sentence": sentence,
                "section_kind": None,
                "page": None,
                "source": source.value,
                "intents": list(ref.intents),
            }
            if ref.is_influential is not None:
                element["is_influential"] = ref.is_influential
            elements.append(element)
        edge.contexts = elements
        return
    contexts: dict[str, Any] = dict(raw or {})
    entry = dict(contexts.get(source.value) or {})
    merged: dict[str, Any] = {
        "contexts": list(dict.fromkeys([*entry.get("contexts", []), *ref.contexts])),
        "intents": list(dict.fromkeys([*entry.get("intents", []), *ref.intents])),
    }
    if ref.is_influential is not None:
        merged["is_influential"] = ref.is_influential
    contexts[source.value] = merged
    edge.contexts = contexts


def _merge_edge(edge: Citation, source: SourceName, ref: SourceRef) -> None:
    edge.sources = sorted(set(edge.sources or []) | {source.value})
    _merge_contexts(edge, source, ref)


def _compose_raw(ref: SourceRef) -> str | None:
    """A readable raw reference string for unresolved refs when the source gave none."""
    parts: list[str] = []
    if ref.authors:
        parts.append(", ".join(ref.authors))
    if ref.title:
        parts.append(ref.title)
    if ref.year is not None:
        parts.append(f"({ref.year})")
    return ". ".join(parts) or None


def _fill_raw_fields(edge: Citation, ref: SourceRef) -> None:
    """Store the id-less reference's structured fields on the raw citation
    (``citations.raw_*``), filling only the columns still NULL (an earlier row for the same raw
    string may already carry them)."""
    if edge.raw_title is None:
        edge.raw_title = ref.title
    if edge.raw_year is None:
        edge.raw_year = ref.year
    if edge.raw_authors is None:
        edge.raw_authors = display_authors(ref.authors)


class ResolveStep:
    """The ``resolve`` step: metadata from the sources, references stored as citations."""

    name = StepName.RESOLVE

    def __init__(self, *, clients: Mapping[SourceName, SourceClient], settings: Settings) -> None:
        self._clients = clients
        self._settings = settings

    async def run(self, ctx: StepContext) -> StepResult:
        session = ctx.session
        paper = await session.get(Paper, ctx.paper_id)
        if paper is None:
            raise LookupError(f"paper {ctx.paper_id} not found")
        ids = _ids_of(paper)
        page_metadata: PageMetadata | None = None
        if ids.is_empty():
            # URL-only placeholder paper: resolve the landing page to an identifier first
            # and claim it on *this* row (upsert_paper could not match the placeholder — it has
            # no ids and no title — and would insert a second row).
            landing_url = await _landing_url(session, paper.id)
            if landing_url is None:
                raise ValueError(
                    f"paper {paper.id} has no external identifier and no landing URL to resolve"
                )
            crossref = self._clients.get(SourceName.CROSSREF)
            searcher: BibliographicSearcher | None = None
            alternative_id_searcher: AlternativeIdSearcher | None = None
            if crossref is not None:
                if hasattr(crossref, "search_bibliographic"):
                    searcher = cast(BibliographicSearcher, crossref)
                if hasattr(crossref, "lookup_by_alternative_id"):
                    alternative_id_searcher = cast(AlternativeIdSearcher, crossref)
            resolution = await resolve_landing_page(
                UnresolvedUrl(url=landing_url),
                settings=self._settings,
                searcher=searcher,
                alternative_id_searcher=alternative_id_searcher,
            )
            page_metadata = resolution.page_metadata
            if resolution.identifier is None:
                if resolution.refused:
                    reason = (
                        f"HTTP {resolution.fetch_status}"
                        if resolution.fetch_status is not None
                        else "a bot-challenge page"
                    )
                    raise PermanentStepError(
                        f"{resolution.host} refused automated access ({reason}) and no confident "
                        "match was found by title; add this paper by DOI instead"
                    )
                # No identifier anywhere (page tags, the page's own BibTeX/JSON-LD DOI, the
                # slug title search): fill the paper from the page's own metadata when it
                # carries a title and at least one author.
                record = _landing_page_record(
                    page_metadata, ids=ExternalIds(), landing_url=resolution.url
                )
                if record is not None and page_metadata is not None and page_metadata.authors:
                    paper = (await upsert_paper(session, record)).paper
                    await _store_page_pdf_candidate(session, paper.id, page_metadata)
                    await ensure_citation_key(session, paper)
                    await self._store_references(session, ctx, paper, ExternalIds(), None, [record])
                    return StepResult.proceed()
                raise PermanentStepError(
                    f"No paper metadata found on {resolution.host}: the page has no citation tags "
                    "and no catalogue knows it. Add the paper by its DOI or arXiv ID instead."
                )
            paper = await _claim_identifier(session, paper, resolution.identifier)
            ids = _ids_of(paper)

        identifiers = ids.identifiers()
        records: list[SourcePaper] = []
        s2_record, s2_identifier = await self._gather_s2(identifiers)
        if s2_record is not None:
            records.append(s2_record)
            # upsert_paper may merge this paper into a duplicate; always continue with the
            # surviving row.
            paper = (await upsert_paper(session, s2_record)).paper
        # Fill-ins only for fields still missing after the primary (S2) record (design §17 Q6):
        # e.g. when S2 has no abstract, the id's own source is asked; when S2 answered fully,
        # no fill-in request is made at all. For a DOI, DataCite is asked only after Crossref
        # left fields missing as well.
        for name, identifier in fillin_targets(ids):
            client = self._clients.get(name)
            if client is None:
                continue
            missing = await self._missing_fields(session, paper)
            if not missing & _FILLIN_FIELDS[name]:
                continue
            record = await client.get_paper(identifier)
            if record is not None:
                records.append(record)
                paper = (await upsert_paper(session, record)).paper
        if not records:
            # No source knows this identifier. When the paper came from a landing page whose
            # own metadata carries a title, the page fills the paper (the DOI stays on it);
            # otherwise keep the ids (and landing URL) on the row so the paper is still
            # dedup-able and the rest of the pipeline can run.
            landing_record = _landing_page_record(
                page_metadata, ids=ids, landing_url=await _landing_url(session, paper.id)
            )
            records = [
                landing_record
                if landing_record is not None
                else SourcePaper(
                    source=_ID_SOURCE[identifiers[0].kind],
                    ids=ids,
                    landing_url=await _landing_url(session, paper.id),
                )
            ]
            paper = (await upsert_paper(session, records[0])).paper
        elif page_metadata is not None:
            # A catalogue answered: the page's own metadata still fills what the catalogues left
            # empty (DataCite records often carry no abstract), at the lowest precedence and
            # without its author list, so the catalogue's authors are never extended.
            complement = _landing_page_record(
                page_metadata, ids=ids, landing_url=await _landing_url(session, paper.id)
            )
            if complement is not None:
                complement = complement.model_copy(update={"authors": []})
                paper = (await upsert_paper(session, complement)).paper
        if page_metadata is not None:
            await _store_page_pdf_candidate(session, paper.id, page_metadata)

        # The metadata is filled now — ensure the paper's citation key: computed when
        # missing, recomputed when the stored one is a placeholder (a key built while
        # author/year/title was missing). A paper with neither title nor first author keeps
        # NULL (the add path never assigns a key, so it never waits on the key's unique index).
        # upsert_paper already did this per record; this also covers the URL-only claim and
        # merges, and is idempotent.
        await ensure_citation_key(session, paper)

        await self._store_references(session, ctx, paper, ids, s2_identifier, records)
        return StepResult.proceed()

    async def _gather_s2(
        self, identifiers: list[Identifier]
    ) -> tuple[SourcePaper | None, Identifier | None]:
        """S2 primary: one batch call over all the paper's ids, references embedded. Returns
        the first non-empty record and the identifier S2 answered for.

        A **permanent** (non-retryable) S2 error for the seed paper does not fail the step:
        it is logged and the fill-in sources below provide the metadata instead.
        :class:`~paperz.contracts.sources.SourceUnavailable` still propagates, so transient
        failures keep the runner's defer behaviour (design §6.7).
        """
        s2 = self._clients.get(SourceName.S2)
        if s2 is None or not identifiers:
            return None, None
        try:
            batch = await s2.get_papers(identifiers)
        except SourceUnavailable:
            raise  # transient: the runner defers the item without consuming an attempt
        except SourceError as exc:
            logger.warning(
                "resolve: S2 batch lookup for %s failed permanently (%s); "
                "continuing with the fill-in sources",
                [str(i) for i in identifiers],
                exc,
            )
            return None, None
        for identifier, record in zip(identifiers, batch, strict=True):
            if record is not None:
                return record, identifier
        return None, None

    async def _missing_fields(self, session: AsyncSession, paper: Paper) -> set[str]:
        """The metadata fields still empty on the paper row (fill-ins are only called for these)."""
        missing: set[str] = set()
        if not paper.title:
            missing.add("title")
        if paper.year is None:
            missing.add("year")
        if not paper.venue:
            missing.add("venue")
        if not paper.abstract:
            missing.add("abstract")
        has_authors = (
            await session.execute(
                select(func.count())
                .select_from(PaperAuthor)
                .where(PaperAuthor.paper_id == paper.id)
            )
        ).scalar_one()
        if not has_authors:
            missing.add("authors")
        if await _landing_url(session, paper.id) is None:
            missing.add("landing_url")
        return missing

    async def _reference_list(
        self,
        ids: ExternalIds,
        s2_identifier: Identifier | None,
        records: list[SourcePaper],
    ) -> tuple[SourceName | None, list[SourceRef] | None]:
        """The reference list to store: the S2 batch record's **embedded** references when usable
        (non-empty and not truncated — no extra request), then ``GET /paper/{id}/references``
        as a fallback when the embedded list was elided/absent/truncated, then any other record
        that carries one, then the fill-in clients' ``get_references``."""
        for record in records:
            if record.source == SourceName.S2 and _embedded_refs_usable(record):
                return SourceName.S2, record.references
        s2 = self._clients.get(SourceName.S2)
        if s2 is not None and s2_identifier is not None:
            refs = await s2.get_references(s2_identifier)
            if refs is not None:
                return SourceName.S2, refs
        for record in records:
            if record.references is not None:
                return record.source, record.references
        for name, identifier in fillin_targets(ids):
            client = self._clients.get(name)
            if client is None:
                continue
            refs = await client.get_references(identifier)
            if refs is not None:
                return name, refs
        return None, None

    async def _store_references(
        self,
        session: AsyncSession,
        ctx: StepContext,
        paper: Paper,
        ids: ExternalIds,
        s2_identifier: Identifier | None,
        records: list[SourcePaper],
    ) -> None:
        ref_source, refs = await self._reference_list(ids, s2_identifier, records)
        if refs is None:
            return
        # A merge during the upserts above may have repointed the queue item to the surviving
        # paper; always cite from the item's current paper.
        item = await session.get(QueueItem, ctx.queue_item_id)
        citing_id = item.paper_id if item is not None else paper.id

        existing = (
            (await session.execute(select(Citation).where(Citation.citing_id == citing_id)))
            .scalars()
            .all()
        )
        resolved: dict[UUID, Citation] = {}
        raw: dict[str, Citation] = {}
        filtered = 0
        for row in existing:
            if row.cited_id is not None:
                resolved[row.cited_id] = row
            elif row.raw_reference:
                raw[row.raw_reference] = row

        for ref in refs:
            # Backstop: a stub paper is never created from an invalid identifier (e.g. a
            # table number a source read as a DOI) — the ids are sanitized first, and when
            # nothing valid is left the entry takes the raw path below.
            ref_ids = sanitize_external_ids(ref.ids)
            if not ref_ids.is_empty():
                stub = SourcePaper(
                    source=ref_source or SourceName.S2,
                    ids=ref_ids,
                    title=ref.title,
                    authors=[SourceAuthor(name=name) for name in ref.authors],
                    year=ref.year,
                )
                result = await upsert_paper(session, stub, discovered_from=citing_id)
                cited = result.paper
                # A brand-new stub is a reference: not in the library, never processed
                # (``unprocessed`` is the insert default), and never enqueued.
                if cited.id == citing_id:
                    continue  # self-reference
                edge = resolved.get(cited.id)
                if edge is None:
                    edge = Citation(
                        citing_id=citing_id,
                        cited_id=cited.id,
                        raw_reference=ref.raw,
                        sources=[(ref_source or SourceName.S2).value],
                        contexts=_contexts(ref_source or SourceName.S2, ref),
                    )
                    session.add(edge)
                    resolved[cited.id] = edge
                else:
                    _merge_edge(edge, ref_source or SourceName.S2, ref)
            else:
                # Junk filter (PR "resolve unresolved references"): an id-less reference whose
                # title is not a plausible title (S2 sometimes stores sentence fragments of the
                # citing paper as "references", e.g. "We provide examples of the pre-training
                # tasks in the following") is not stored as a citation at all. Entries WITH ids
                # are never dropped by this check.
                if ref.title is not None and not is_plausible_reference_title(ref.title):
                    filtered += 1
                    logger.info(
                        "resolve: dropping implausible id-less reference title %r", ref.title[:120]
                    )
                    continue
                text = ref.raw or _compose_raw(ref)
                if not text:
                    continue
                edge = raw.get(text)
                if edge is None:
                    edge = Citation(
                        citing_id=citing_id,
                        cited_id=None,
                        raw_reference=text,
                        sources=[(ref_source or SourceName.S2).value],
                        contexts=_contexts(ref_source or SourceName.S2, ref),
                        # The structured fields of the raw citation (title, year, authors).
                        raw_title=ref.title,
                        raw_year=ref.year,
                        raw_authors=display_authors(ref.authors),
                    )
                    session.add(edge)
                    raw[text] = edge
                else:
                    _merge_edge(edge, ref_source or SourceName.S2, ref)
                    # A raw citation updated by another source run keeps gaining fields.
                    _fill_raw_fields(edge, ref)
        if filtered:
            logger.info(
                "resolve: filtered %d implausible id-less reference entries of paper %s",
                filtered,
                citing_id,
            )
        await session.flush()
