"""The ``parse`` pipeline step (design §5, §6.4).

For a paper with a stored PDF the step:

1. picks the paper's PDF artifact (preferring the **published version's** PDF when several
   exist — a preprint-server copy, ``source`` arXiv/bioRxiv, loses against a publisher/Unpaywall/
   uploaded one; newest first within a group) and reads the bytes from the blob store;
2. calls GROBID's ``processFulltextDocument`` through the
   :class:`~paperz.contracts.parsing.GrobidClient` and parses the TEI with
   :func:`~paperz.parsing.tei.parse_tei`;
3. stores the raw TEI in the blob store (namespace ``tei``) and upserts ``paper_texts``;
4. fills ``papers.abstract`` from the parsed abstract when no source provided one
   (:func:`fill_abstract_from_parse`), and **replaces** ``paper_sections`` and ``chunks`` for
   the paper (idempotent re-parse) — sections
   from the parsed document, chunks from :mod:`paperz.pipeline.chunking`. A chunk whose text is
   unchanged keeps its embedding (matched by text hash, see
   :func:`~paperz.pipeline.chunking.store_chunks`); chunks whose text changed come back without
   one. When this queue item will **not** run the ``analyze`` step (its ``steps`` subset excludes
   it — e.g. a reprocess with ``steps=[parse]``), the step extends its own item so the runner
   continues into ``analyze`` restricted to the ``embed`` sub-step
   (``queue_items.analysis_substeps = [..., embed]``): the embed sub-step then runs **in the same
   queue item** and no chunk stays without an embedding. A normal pipeline run chains
   parse → analyze anyway, so nothing is scheduled there. The parsed document's **figures and
   tables** (``ParsedDocument.figures``) are likewise replaced in ``paper_figures``, in the same
   transaction (:func:`replace_figures`).
5. matches the parsed references to the paper's citations and merges the in-text mentions into
   ``citations.contexts`` (:mod:`paperz.pipeline.references`);
6. runs the regex artifact pass (:mod:`paperz.pipeline.artifacts_regex`);
7. stages the paper's remaining **raw** citations (``cited_id IS NULL``)
   (:func:`~paperz.pipeline.reference_resolution.stage_raw_references`): the junk filter, the
   local dedup, the **identifier stage** (the arXiv/DOI/PMID/PMCID written in the reference's
   link or text — local id lookup, then one S2 ``get_papers`` batch per paper, unknown ids
   become id-plus-written-fields stubs), and the classification of the edges still raw (web /
   not-searchable / **pending** for the background ``reference-search`` job). **No title search
   happens in the parse step** — that is the periodic job's work
   (:mod:`paperz.queue.reference_search`), which resolves the pending edges from the stored
   ``raw_*`` columns. Source unavailability in the identifier stage never fails the step: the
   affected edges stay raw and ``pending``. **Reprocessing the ``parse`` step re-runs this
   staging** (and resets the raw edges' search status).

**Error mapping** (the runner's contract, ``paperz.pipeline.base``):

- :class:`~paperz.contracts.parsing.GrobidRejected` (corrupt/encrypted/not-a-PDF) →
  :class:`~paperz.pipeline.base.PermanentStepError` with a clear message — retrying cannot help;
- :class:`~paperz.contracts.parsing.GrobidUnavailable` propagates → the runner defers (no attempt
  consumed);
- :class:`~paperz.parsing.client.GrobidServerError` propagates → ordinary failure, consumes
  attempts;
- GROBID returning unparseable XML → permanent failure of the file;
- a paper reaching parse **without a stored PDF is a bug** (pdf_search parks ``needs_pdf`` before
  parse) → :class:`PermanentStepError` with a clear message.

The step runs inside the runner's per-step transaction and never commits. The raw TEI is written
to the blob store *before* that transaction commits: the store is content-addressed (same bytes
-> same key), so a step that fails or is rolled back later leaves at most an orphan blob under
the TEI namespace, which is harmless and simply overwritten on the next successful parse.
``build_steps`` registers the step only when a ``GrobidClient`` is configured (the production
build always builds one from ``settings.grobid_url``); without one it keeps the
``NoopStep`` placeholder.
"""

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.blobstore import BlobNotFound, BlobStore
from paperz.contracts.domain import ArtifactKind, SourceName
from paperz.contracts.parsing import GrobidClient, GrobidRejected, ParsedDocument, ParsedFigure
from paperz.contracts.pipeline import StepContext, StepName, StepResult
from paperz.contracts.repos import CacheRepo
from paperz.contracts.sources import SourceClient
from paperz.models.analysis import Chunk, PaperSection, PaperText
from paperz.models.figures import PaperFigure
from paperz.models.papers import Artifact, Paper
from paperz.models.queue import QueueItem
from paperz.parsing.tei import parse_tei
from paperz.pipeline.artifacts_regex import extract_artifact_hits, store_regex_artifacts
from paperz.pipeline.base import PermanentStepError
from paperz.pipeline.chunking import build_chunks, store_chunks
from paperz.pipeline.reference_resolution import stage_raw_references
from paperz.pipeline.references import apply_grobid_references
from paperz.references.reconcile import load_s2_refs, reconcile_s2_edges
from paperz.references.triage import plan_reconciliation

__all__ = [
    "PARSED_ABSTRACT_MIN_CHARS",
    "TEI_EXT",
    "TEI_NAMESPACE",
    "ParseStep",
    "fill_abstract_from_parse",
    "replace_figures",
    "select_pdf_artifact",
]

logger = logging.getLogger(__name__)

#: Blob-store namespace of the raw GROBID TEI (the PDF lives under ``pdf/``, see
#: ``paperz.pipeline.pdf_fetch``).
TEI_NAMESPACE = "tei"
TEI_EXT = "xml"

#: PDF artifacts from preprint servers lose against publisher/Unpaywall/uploaded copies when
#: several PDFs exist for one paper (design §4.1: the published PDF is preferred for parsing).
_PREPRINT_PDF_SOURCES = frozenset({SourceName.ARXIV, SourceName.BIORXIV})


async def select_pdf_artifact(session: AsyncSession, paper_id: UUID) -> Artifact | None:
    """The paper's PDF artifact to parse, or ``None`` when it has no stored PDF.

    Preference order when several exist: non-preprint sources first (a preprint-server copy is
    the accepted manuscript, not the published version), then the most recently added. Only
    artifacts with a ``storage_key`` (bytes actually in the blob store) are considered.
    """
    rows = (
        (
            await session.execute(
                select(Artifact)
                .where(
                    Artifact.paper_id == paper_id,
                    Artifact.kind == ArtifactKind.PDF,
                    Artifact.storage_key.is_not(None),
                )
                .order_by(Artifact.created_at)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return None

    def rank(artifact: Artifact) -> tuple[bool, float]:
        preprint = artifact.source in _PREPRINT_PDF_SOURCES
        created = artifact.created_at.timestamp() if artifact.created_at else 0.0
        return (preprint, -created)

    return min(rows, key=rank)


#: A parsed abstract shorter than this is not copied to ``papers.abstract`` (GROBID sometimes
#: returns a fragment or a stray heading there).
PARSED_ABSTRACT_MIN_CHARS = 100


async def replace_figures(
    session: AsyncSession, paper_id: UUID, figures: Sequence[ParsedFigure]
) -> int:
    """REPLACE the paper's ``paper_figures`` rows with ``figures`` (idempotent re-parse: the
    old rows go first, in the caller's transaction). Returns the number of rows written.

    Shared by the parse step and the ``backfill_figures`` devtool (which re-reads the stored TEI),
    so both write the same rows.
    """
    await session.execute(delete(PaperFigure).where(PaperFigure.paper_id == paper_id))
    await session.flush()
    for figure in figures:
        session.add(
            PaperFigure(
                paper_id=paper_id,
                ordinal=figure.ordinal,
                kind=figure.kind,
                label=figure.label,
                caption=figure.caption,
                page=figure.page,
                bbox=figure.bbox.model_dump() if figure.bbox is not None else None,
            )
        )
    await session.flush()
    return len(figures)


def fill_abstract_from_parse(paper: Paper, parsed_abstract: str | None) -> bool:
    """Fill ``papers.abstract`` from the abstract GROBID parsed out of the PDF, when no source
    provided one (a page or DataCite record without an abstract, an uploaded PDF). Fill-only:
    an existing abstract is never replaced. Recorded as ``regex_extracted`` (machine-extracted
    from the PDF), so a later catalogue record does not overwrite it either. Returns whether the
    abstract was filled."""
    if paper.abstract and paper.abstract.strip():
        return False
    text = (parsed_abstract or "").strip()
    if len(text) < PARSED_ABSTRACT_MIN_CHARS:
        return False
    paper.abstract = text
    field_sources = dict(paper.field_sources or {})
    field_sources["abstract"] = SourceName.REGEX_EXTRACTED
    paper.field_sources = field_sources
    return True


class ParseStep:
    """The ``parse`` step: PDF → GROBID TEI → ``paper_texts``/``paper_sections``/``chunks``/
    citation contexts/regex artifacts/raw-citation staging (junk filter, local dedup,
    identifier stage, classification — no title search; that is the background job's work).

    ``clients`` are the source clients used by the identifier stage at the end of the step; when
    none are injected the stage is skipped (tests that do not exercise it). ``cache`` is the
    ``external_cache`` repo, used for the S2 reference-list load (not for searches — the parse
    step runs none).
    """

    name = StepName.PARSE

    def __init__(
        self,
        *,
        grobid: GrobidClient,
        blob_store: BlobStore,
        clients: Mapping[SourceName, SourceClient] | None = None,
        cache: CacheRepo | None = None,
    ) -> None:
        self._grobid = grobid
        self._blob_store = blob_store
        self._clients = clients
        self._cache = cache

    async def run(self, ctx: StepContext) -> StepResult:
        session = ctx.session
        paper = await session.get(Paper, ctx.paper_id)
        if paper is None:
            raise LookupError(f"paper {ctx.paper_id} not found")

        artifact = await select_pdf_artifact(session, paper.id)
        if artifact is None:
            raise PermanentStepError(
                f"paper {paper.id} reached the parse step without a stored PDF "
                f"(pdf_status={paper.pdf_status.value}); this is a pipeline bug — the pdf_search "
                "step should have parked it as needs_pdf or stored a PDF"
            )
        assert artifact.storage_key is not None  # select_pdf_artifact filters on it
        try:
            pdf = await self._blob_store.get(artifact.storage_key)
        except BlobNotFound as exc:
            raise PermanentStepError(
                f"the PDF blob {artifact.storage_key} of paper {paper.id} "
                f"({artifact.url or 'uploaded'}) is missing from the blob store: {exc}"
            ) from exc

        try:
            result = await self._grobid.process_fulltext(pdf)
        except GrobidRejected as exc:
            raise PermanentStepError(
                f"GROBID cannot parse the PDF of paper {paper.id} "
                f"({artifact.url or artifact.storage_key}): {exc}"
            ) from exc
        # GrobidUnavailable propagates (the runner defers); GrobidServerError propagates
        # (ordinary failure, consumes attempts).

        try:
            doc = parse_tei(result.tei)
        except ValueError as exc:
            raise PermanentStepError(
                f"GROBID returned unparseable TEI for paper {paper.id}: {exc}"
            ) from exc

        tei_blob = await self._blob_store.put(
            result.tei.encode("utf-8"), namespace=TEI_NAMESPACE, ext=TEI_EXT
        )
        await self._upsert_paper_text(
            session, paper.id, tei_blob.key, result.grobid_version or doc.grobid_version
        )
        section_ids = await self._replace_sections(session, paper.id, doc)
        n_figures = await replace_figures(session, paper.id, doc.figures)
        fill_abstract_from_parse(paper, doc.abstract)
        chunks = build_chunks(doc.sections, mentions=doc.mentions)
        n_chunks = await store_chunks(session, paper.id, section_ids, chunks)
        n_unembedded = await self._schedule_embed_for_unembedded_chunks(ctx, paper)
        # Reconcile S2's reference list with GROBID's. The list is read without the
        # network (response cache, else the paper's current S2 edges); the plan decides the
        # clear cases deterministically and records the ambiguous ones as pending checks for
        # the check_references sub-step (which runs before references, so a wrong link is never
        # fetched).
        s2_refs = await load_s2_refs(self._cache, session, paper)
        plan = plan_reconciliation(doc.references, s2_refs)
        ref_stats = await apply_grobid_references(session, citing=paper, doc=doc, plan=plan)
        s2_stats = await reconcile_s2_edges(
            session, citing=paper, doc=doc, s2_refs=s2_refs, plan=plan
        )
        hits = extract_artifact_hits(
            doc.sections, reference_texts=[ref.raw or "" for ref in doc.references]
        )
        n_artifacts = await store_regex_artifacts(session, paper.id, hits)
        resolution_stats = None
        if self._clients is not None:
            resolution_stats = await stage_raw_references(
                session,
                citing=paper,
                clients=self._clients,
                doc=doc,
            )
        await session.flush()

        logger.info(
            "parse step: paper %s parsed with GROBID %s: %d sections, %d chunks, %d figures, "
            "%d references (%d matched, %d edges created, %d stubs, %d raw, %d artifacts dropped, "
            "%d checks), s2 side: %d merged, %d noise dropped, %d checks, "
            "%d regex artifacts, "
            "raw-citation staging: %d raw (%d resolved incl. %d by id, %d merged, %d junk "
            "removed, %d web, %d not searchable, %d pending%s)",
            paper.id,
            result.grobid_version or doc.grobid_version,
            len(doc.sections),
            n_chunks,
            n_figures,
            ref_stats.references,
            ref_stats.matched_edges,
            ref_stats.edges_created,
            ref_stats.stubs_created,
            ref_stats.raw_edges_created,
            ref_stats.artifacts_dropped,
            ref_stats.checks_recorded,
            s2_stats.merged_into_grobid,
            s2_stats.noise_dropped,
            s2_stats.checks_recorded,
            n_artifacts,
            resolution_stats.raw if resolution_stats else 0,
            resolution_stats.resolved if resolution_stats else 0,
            resolution_stats.linked_by_id if resolution_stats else 0,
            resolution_stats.merged_into_existing if resolution_stats else 0,
            resolution_stats.junk_removed if resolution_stats else 0,
            resolution_stats.web if resolution_stats else 0,
            resolution_stats.not_searchable if resolution_stats else 0,
            resolution_stats.pending if resolution_stats else 0,
            (
                f", s2 unavailable ({','.join(resolution_stats.sources_unavailable)})"
                if resolution_stats and resolution_stats.sources_unavailable
                else ""
            ),
        )
        if n_unembedded:
            logger.info(
                "parse step: paper %s has %d chunk(s) without an embedding after the re-parse",
                paper.id,
                n_unembedded,
            )
        return StepResult.proceed()

    async def _schedule_embed_for_unembedded_chunks(self, ctx: StepContext, paper: Paper) -> int:
        """Make sure a re-parse never leaves chunks without an embedding.

        :func:`~paperz.pipeline.chunking.store_chunks` keeps the embedding of every chunk whose
        text is unchanged, so only the changed chunks come back unembedded. When this queue item
        **will** run the ``analyze`` step (``steps`` NULL or containing ``analyze`` — a normal
        pipeline run chains parse → analyze), its ``embed`` sub-step embeds them, and there is
        nothing to schedule. When only ``parse`` runs (a reprocess whose ``steps`` subset excludes
        ``analyze``), the item is extended here — inside the step's own transaction, so it commits
        atomically with the new chunks: ``analyze`` is appended to ``queue_items.steps`` and the
        ``embed`` sub-step to ``queue_items.analysis_substeps`` (the same columns the reprocess
        service sets, ``paperz.admin.reprocess.enqueue_reprocess``). The runner re-reads the
        item's step set at every step boundary (``paperz.pipeline.base.Pipeline.run_item``), so
        it continues into ``analyze`` restricted to ``embed`` — in the same queue item.

        Returns how many chunks are still unembedded (0 when nothing needed scheduling).
        """
        unembedded = int(
            (
                await ctx.session.execute(
                    select(func.count())
                    .select_from(Chunk)
                    .where(Chunk.paper_id == paper.id, Chunk.embedding.is_(None))
                )
            ).scalar_one()
        )
        if unembedded == 0:
            return 0
        item = await ctx.session.get(QueueItem, ctx.queue_item_id)
        if item is None:
            return unembedded
        steps = list(item.steps) if item.steps is not None else None
        if steps is None or StepName.ANALYZE in steps:
            return unembedded  # analyze runs in this item; its embed sub-step covers the rest
        item.steps = [*steps, StepName.ANALYZE]
        substeps = list(item.analysis_substeps or [])
        if AnalysisSubstepName.EMBED not in substeps:
            substeps.append(AnalysisSubstepName.EMBED)
        item.analysis_substeps = substeps
        await ctx.session.flush()
        logger.info(
            "parse step: paper %s re-parse left %d chunk(s) unembedded; scheduled the embed "
            "sub-step on queue item %s (steps -> %s, analysis_substeps -> %s)",
            paper.id,
            unembedded,
            item.id,
            [step.value for step in item.steps],
            [substep.value for substep in item.analysis_substeps],
        )
        return unembedded

    async def _upsert_paper_text(
        self,
        session: AsyncSession,
        paper_id: UUID,
        tei_storage_key: str,
        grobid_version: str | None,
    ) -> None:
        """Upsert the ``paper_texts`` row (``paper_id`` is the PK, so a re-parse updates it)."""
        row = await session.get(PaperText, paper_id)
        parsed_at = datetime.now(UTC)
        if row is None:
            session.add(
                PaperText(
                    paper_id=paper_id,
                    tei_storage_key=tei_storage_key,
                    parsed_at=parsed_at,
                    grobid_version=grobid_version,
                )
            )
        else:
            row.tei_storage_key = tei_storage_key
            row.parsed_at = parsed_at
            row.grobid_version = grobid_version
        await session.flush()

    async def _replace_sections(
        self, session: AsyncSession, paper_id: UUID, doc: ParsedDocument
    ) -> dict[int, UUID]:
        """REPLACE the paper's ``paper_sections`` with the parsed document's sections
        (idempotent re-parse: old sections — and their chunks, via the FK cascade — go first).

        Returns ``{section ordinal: row id}`` for the chunk inserts.
        """
        await session.execute(delete(PaperSection).where(PaperSection.paper_id == paper_id))
        await session.flush()
        section_ids: dict[int, UUID] = {}
        for section in doc.sections:
            row = PaperSection(
                paper_id=paper_id,
                ordinal=section.ordinal,
                kind=section.kind,
                heading=section.heading,
                number=section.number,
                text=section.text,
                page_from=section.page_from,
                page_to=section.page_to,
            )
            session.add(row)
            await session.flush()
            section_ids[section.ordinal] = row.id
        return section_ids
