"""Pipeline steps (design §5, §6.7).

``resolve``, ``pdf_search`` and ``references`` are the initial steps; ``parse`` is the real
:class:`~paperz.pipeline.steps.parse.ParseStep` whenever a GROBID client is available, and
``analyze`` is the :class:`~paperz.pipeline.steps.analyze.AnalyzeStep` orchestrator
whenever an LLM client is available (both built in production, injected in tests). When an LLM
client is available, ``pdf_search`` also gets the ``on_needs_pdf`` hook
(:func:`_needs_pdf_hooks`): the abstract-basis type classification, **labelling and paper
embedding** it runs right before parking a paper as ``needs_pdf``, plus the reference-metadata
fetch (a parked library paper never reaches the ``references`` step, so its references' metadata
is fetched here, best-effort).

:func:`build_steps` exposes the steps for the worker (``paperz.queue.registry`` loads it with no
arguments). With no arguments it builds its collaborators from :func:`get_settings`: a
sessionmaker for the Postgres repos (:func:`~paperz.core.source_repos.build_pg_repos`),
:func:`~paperz.sources.build_sources` on those repos (which also provides the
:class:`~paperz.contracts.sources.PdfCandidateProvider`), the GROBID client
(:func:`~paperz.parsing.build_grobid_client`, built together with the source clients so E2E can
point ``PAPERZ_GROBID_URL`` at the mock), the blob store
:func:`~paperz.core.blobstore.create_blob_store`, and the LLM client
(:func:`~paperz.llm.build_llm_client` over the same sessionmaker, so the analyze step's Postgres
repos share the worker's engine). Tests inject fakes (``contracts.fakes``) through the keyword
arguments instead — including ``grobid`` and ``llm``; when the source clients are injected and no
``grobid``/``llm`` is given, no GROBID/LLM client is built and ``parse``/``analyze`` keep the
:class:`~paperz.pipeline.base.NoopStep` placeholders (tests that do not exercise
parsing/analysis).

The returned :class:`StepRegistry` is a plain ``dict`` of steps plus the resources ``build_steps``
itself created (the SQLAlchemy engine, the shared ``httpx.AsyncClient`` behind the source
clients, the GROBID client and the LLM client): :meth:`StepRegistry.aclose` closes them, and the
worker calls it on shutdown, so no connection pool, HTTP connection or client is left
dangling. Injected collaborators are never closed — the caller owns them.
"""

import logging
from collections.abc import Mapping

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from paperz.contracts.analysis import AnalysisContext, AnalysisSubstepName
from paperz.contracts.blobstore import BlobStore
from paperz.contracts.domain import SourceName
from paperz.contracts.events import AnalysisProgress
from paperz.contracts.llm import LlmClient, PromptRepo
from paperz.contracts.parsing import GrobidClient
from paperz.contracts.pipeline import Step, StepContext, StepName
from paperz.contracts.repos import CacheRepo
from paperz.contracts.sources import PdfCandidateProvider, SourceClient, SourceError
from paperz.core.blobstore import create_blob_store
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import build_pg_repos
from paperz.core.source_usage import PgSourceUsageRecorder
from paperz.llm import DbSettingsReader, PgPromptRepo, build_llm_client
from paperz.llm.settings import SettingsReader
from paperz.models.papers import Paper
from paperz.parsing import build_grobid_client
from paperz.pipeline.base import NoopStep
from paperz.pipeline.steps.analyze import AnalyzeStep
from paperz.pipeline.steps.analyze.classify_type import ClassifyTypeSubstep
from paperz.pipeline.steps.analyze.embed import EmbedSubstep
from paperz.pipeline.steps.analyze.label import LabelSubstep
from paperz.pipeline.steps.parse import ParseStep
from paperz.pipeline.steps.pdf_search import NeedsPdfHook, PdfSearchStep
from paperz.pipeline.steps.reference_metadata import ReferenceMetadataStep, fetch_reference_metadata
from paperz.pipeline.steps.resolve import ResolveStep
from paperz.sources import build_sources

logger = logging.getLogger(__name__)

__all__ = [
    "AnalyzeStep",
    "ParseStep",
    "PdfSearchStep",
    "ReferenceMetadataStep",
    "ResolveStep",
    "StepRegistry",
    "build_steps",
]


def _needs_pdf_classifier(
    llm: LlmClient, prompts: PromptRepo, settings_reader: SettingsReader
) -> NeedsPdfHook:
    """The hook ``pdf_search`` calls right before parking a paper as
    ``needs_pdf`` — the abstract-basis sub-steps run on the step's own session: first
    ``classify_type`` (classifies from the title + abstract), then ``label`` (labels against
    the whole vocabulary from the title + abstract) and ``embed`` (the paper embedding
    from the title + abstract), each recording the basis as a ``|basis=abstract`` part of the
    row's ``prompt_version`` / of ``papers.embedding_model`` and each skipped when already
    current. Like the ``analyze`` step's sub-step loop, the hook publishes an
    :class:`~paperz.contracts.events.AnalysisProgress` event per sub-step it runs, so the queue
    view shows the LLM work happening inside ``pdf_search``. The closure stays a thin adapter so
    ``pdf_search`` never imports the analyze package. ``pdf_search`` catches
    ``LlmUnavailable``/``LlmError`` around the hook, so LLM errors never block parking (the
    work is retried by a reprocess of ``analyze``)."""
    classify = ClassifyTypeSubstep(prompts=prompts, settings_reader=settings_reader)
    label = LabelSubstep(prompts=prompts, settings_reader=settings_reader)
    embed = EmbedSubstep(settings_reader=settings_reader)

    async def hook(ctx: StepContext) -> None:
        session = ctx.session
        # Keep the ``papers`` ORM object clean while the hook runs: ``find_and_fetch_pdf``
        # leaves ``pdf_status`` set but unflushed on the no-artifact path, and any flush inside
        # a sub-step would emit that ``UPDATE papers`` — holding the row lock across our LLM
        # calls. Revert the pending value to the committed one (the step re-sets ``pdf_status``
        # when it parks, after the hook).
        paper = await session.get(Paper, ctx.paper_id)
        if paper is not None and paper.pdf_status is not None:
            with session.no_autoflush:
                committed_status = (
                    await session.execute(select(Paper.pdf_status).where(Paper.id == paper.id))
                ).scalar_one_or_none()
            if committed_status is not None and paper.pdf_status != committed_status:
                paper.pdf_status = committed_status
        for name, substep in (
            (AnalysisSubstepName.CLASSIFY_TYPE, classify),
            (AnalysisSubstepName.LABEL, label),
            (AnalysisSubstepName.EMBED, embed),
        ):
            analysis_ctx = AnalysisContext(
                paper_id=ctx.paper_id,
                queue_item_id=ctx.queue_item_id,
                session=ctx.session,
                llm=llm,
                publish=ctx.publish,
            )
            if await substep.is_current(analysis_ctx):
                continue
            await ctx.publish(
                AnalysisProgress(
                    item_id=ctx.queue_item_id,
                    paper_id=ctx.paper_id,
                    substep=name.value,
                )
            )
            await substep.run_from_abstract(analysis_ctx)

    return hook


def _needs_pdf_reference_metadata(
    clients: Mapping[SourceName, SourceClient],
) -> NeedsPdfHook:
    """The second half of the ``pdf_search`` park hook: fetch the parked library paper's
    references' metadata (the ``references`` step never runs for a parked paper). Best-effort:
    any failure — including :class:`~paperz.contracts.sources.SourceUnavailable` — is logged and
    swallowed, so parking is never blocked (the references step re-runs the fetch when the paper
    is later processed or added to the library)."""

    async def hook(ctx: StepContext) -> None:
        try:
            await fetch_reference_metadata(ctx.session, ctx.paper_id, clients=clients)
        except SourceError as exc:
            logger.warning(
                "pdf_search: reference-metadata fetch skipped for paper %s: %s", ctx.paper_id, exc
            )
        except Exception:
            logger.exception(
                "pdf_search: reference-metadata fetch failed for paper %s", ctx.paper_id
            )

    return hook


def _compose_needs_pdf_hooks(*hooks: NeedsPdfHook) -> NeedsPdfHook:
    """Run several park hooks in order, each guarded so one failing hook never blocks the park
    or the next hook."""

    async def composed(ctx: StepContext) -> None:
        for hook in hooks:
            try:
                await hook(ctx)
            except Exception:
                logger.exception("pdf_search: needs_pdf hook failed for paper %s", ctx.paper_id)

    return composed


class StepRegistry(dict[StepName, Step]):
    """The step mapping returned by :func:`build_steps`, carrying the resources it created.

    Behaves exactly like the ``dict[StepName, Step]`` it is (the queue registry and
    :class:`~paperz.pipeline.base.Pipeline` consume it as a mapping); :meth:`aclose` additionally
    closes the engine, HTTP client, GROBID client and LLM client that ``build_steps`` built
    itself, so a worker shutdown leaves nothing open. Closing is idempotent.
    """

    def __init__(
        self,
        steps: Mapping[StepName, Step],
        *,
        engine: AsyncEngine | None = None,
        http_client: httpx.AsyncClient | None = None,
        grobid: GrobidClient | None = None,
        llm_client: LlmClient | None = None,
    ) -> None:
        super().__init__(steps)
        self._engine = engine
        self._http_client = http_client
        self._grobid = grobid
        self._llm_client = llm_client
        self._closed = False

    async def aclose(self) -> None:
        """Close the resources ``build_steps`` created (shared HTTP client, GROBID client, LLM
        client, engine). Never touches injected collaborators. Safe to call more than once."""
        if self._closed:
            return
        self._closed = True
        if self._http_client is not None:
            await self._http_client.aclose()
        if self._grobid is not None:
            aclose = getattr(self._grobid, "aclose", None)
            if callable(aclose):
                await aclose()
        if self._llm_client is not None:
            aclose = getattr(self._llm_client, "aclose", None)
            if callable(aclose):
                await aclose()
        if self._engine is not None:
            await self._engine.dispose()


def build_steps(
    *,
    settings: Settings | None = None,
    sessionmaker: async_sessionmaker[AsyncSession] | None = None,
    clients: Mapping[SourceName, SourceClient] | None = None,
    pdf_candidates: PdfCandidateProvider | None = None,
    blob_store: BlobStore | None = None,
    grobid: GrobidClient | None = None,
    llm: LlmClient | None = None,
    prompts: PromptRepo | None = None,
    settings_reader: SettingsReader | None = None,
) -> StepRegistry:
    """Build the step registry: ``resolve``, ``pdf_search``, ``parse``, ``analyze``,
    ``references`` (the last three real when their collaborator is available, no-op otherwise).

    No required arguments: production collaborators come from ``get_settings()`` — a
    sessionmaker over the Postgres repos, ``build_sources(...)`` with those repos, the GROBID
    client from ``settings.grobid_url``, the blob store from ``settings``, and the LLM client
    built by :func:`~paperz.llm.build_llm_client` from the same sessionmaker. The engine, the
    shared HTTP client, the GROBID client and the LLM client created here are owned by the
    returned :class:`StepRegistry` and closed by its :meth:`StepRegistry.aclose` (the worker
    calls it on shutdown). Tests pass fakes via the keyword arguments; injected collaborators
    are not closed. When the source clients are injected and neither ``grobid`` nor ``llm`` is
    given, no GROBID/LLM client is built and ``parse``/``analyze`` stay no-ops (see the module
    docstring).
    """
    settings = settings if settings is not None else get_settings()
    engine: AsyncEngine | None = None
    if sessionmaker is None:
        engine = create_engine(settings)
        sessionmaker = create_sessionmaker(engine)
    http_client: httpx.AsyncClient | None = None
    owned_grobid: GrobidClient | None = None
    owned_llm: LlmClient | None = None
    cache_repo: CacheRepo | None = None
    if clients is None or pdf_candidates is None:
        cache_repo, rate_limiter, breaker = build_pg_repos(sessionmaker)
        built = build_sources(
            settings,
            cache=cache_repo,
            rate_limiter=rate_limiter,
            breaker=breaker,
            usage=PgSourceUsageRecorder(sessionmaker),
        )
        http_client = built.http_client
        if clients is None:
            clients = {client.name: client for client in built.all_clients()}
        if pdf_candidates is None:
            pdf_candidates = built.pdf_candidates
        if grobid is None:
            owned_grobid = build_grobid_client(settings)
            grobid = owned_grobid
        if llm is None:
            # Production wiring: the analyze step's LLM client over the registry's sessionmaker
            # (closed by StepRegistry.aclose together with the engine).
            owned_llm = build_llm_client(settings, sessionmaker)
            llm = owned_llm
    if blob_store is None:
        blob_store = create_blob_store(settings)
    # When an LLM client is available, pdf_search classifies the type, labels and
    # embeds the paper from the title + abstract right before parking it as needs_pdf (the hook;
    # pdf_search itself never imports the analyze package). With no LLM client there is no
    # classifier hook and parking behaves as before. Either way the park hook also fetches the
    # paper's references' metadata (a parked paper never reaches the ``references`` step).
    prompts_repo = prompts if prompts is not None else PgPromptRepo(sessionmaker)
    reader = settings_reader if settings_reader is not None else DbSettingsReader(sessionmaker)
    ref_hook = _needs_pdf_reference_metadata(clients)
    on_needs_pdf: NeedsPdfHook | None
    if llm is not None:
        on_needs_pdf = _compose_needs_pdf_hooks(
            _needs_pdf_classifier(llm, prompts_repo, reader), ref_hook
        )
    else:
        on_needs_pdf = ref_hook
    # The parse step runs only when a GROBID client is configured: the full build above always
    # builds one; a build with injected source collaborators and no ``grobid`` argument keeps the
    # NoopStep placeholder for ``parse`` (tests that do not exercise parsing). The
    # source clients and the cache repo feed the parse step's raw-citation staging (local dedup,
    # the identifier stage's S2 batch, classification); title searches run in the background
    # ``reference-search`` job, never in the step.
    parse_step: Step = (
        ParseStep(grobid=grobid, blob_store=blob_store, clients=clients, cache=cache_repo)
        if grobid is not None
        else NoopStep(StepName.PARSE)
    )
    # Same rule for the analyze step and its LLM client (tests that do not exercise analysis).
    analyze_step: Step = (
        AnalyzeStep(llm=llm, prompts=prompts_repo, settings_reader=reader)
        if llm is not None
        else NoopStep(StepName.ANALYZE)
    )
    return StepRegistry(
        {
            StepName.RESOLVE: ResolveStep(clients=clients, settings=settings),
            StepName.PDF_SEARCH: PdfSearchStep(
                pdf_candidates=pdf_candidates,
                blob_store=blob_store,
                settings=settings,
                on_needs_pdf=on_needs_pdf,
            ),
            StepName.PARSE: parse_step,
            StepName.ANALYZE: analyze_step,
            StepName.REFERENCES: ReferenceMetadataStep(clients=clients),
        },
        engine=engine,
        http_client=http_client,
        grobid=owned_grobid,
        llm_client=owned_llm,
    )
