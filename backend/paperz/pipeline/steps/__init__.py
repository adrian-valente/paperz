"""Sprint-1 pipeline steps (design §5, §6.7; T7): ``resolve``, ``pdf_search``, ``explore``, and
since T20 the real ``parse`` step (``analyze`` stays a no-op until T21a).

:func:`build_steps` exposes the steps for the worker (``paperz.queue.registry`` loads it with no
arguments). With no arguments it builds its collaborators from :func:`get_settings`: a
sessionmaker for the Postgres repos (:func:`~paperz.core.source_repos.build_pg_repos`),
:func:`~paperz.sources.build_sources` on those repos (which also provides the
:class:`~paperz.contracts.sources.PdfCandidateProvider`), the GROBID client
(:func:`~paperz.parsing.build_grobid_client`, built together with the source clients so E2E can
point ``PAPERZ_GROBID_URL`` at the mock), and :func:`~paperz.core.blobstore.create_blob_store`.
Tests inject fakes (``contracts.fakes``) through the keyword arguments instead — including
``grobid``; when the source clients are injected and no ``grobid`` is given, no GROBID client is
built and ``parse`` keeps the sprint-1 :class:`~paperz.pipeline.base.NoopStep` placeholder (tests
that do not exercise parsing).

The returned :class:`StepRegistry` is a plain ``dict`` of steps plus the resources ``build_steps``
itself created (the SQLAlchemy engine, the shared ``httpx.AsyncClient`` behind the source
clients, and the GROBID client): :meth:`StepRegistry.aclose` closes them, and the worker calls it
on shutdown (T26), so no connection pool or HTTP connection is left dangling. Injected
collaborators are never closed — the caller owns them.
"""

from collections.abc import Mapping

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from paperz.contracts.blobstore import BlobStore
from paperz.contracts.domain import SourceName
from paperz.contracts.parsing import GrobidClient
from paperz.contracts.pipeline import Step, StepName
from paperz.contracts.sources import PdfCandidateProvider, SourceClient
from paperz.core.blobstore import create_blob_store
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import build_pg_repos
from paperz.parsing import build_grobid_client
from paperz.pipeline.base import NoopStep
from paperz.pipeline.steps.explore import ExploreStep
from paperz.pipeline.steps.parse import ParseStep
from paperz.pipeline.steps.pdf_search import PdfSearchStep
from paperz.pipeline.steps.resolve import ResolveStep
from paperz.sources import build_sources

__all__ = [
    "ExploreStep",
    "ParseStep",
    "PdfSearchStep",
    "ResolveStep",
    "StepRegistry",
    "build_steps",
]


class StepRegistry(dict[StepName, Step]):
    """The step mapping returned by :func:`build_steps`, carrying the resources it created.

    Behaves exactly like the ``dict[StepName, Step]`` it is (the queue registry and
    :class:`~paperz.pipeline.base.Pipeline` consume it as a mapping); :meth:`aclose` additionally
    closes the engine, HTTP client and GROBID client that ``build_steps`` built itself, so a
    worker shutdown leaves nothing open (T26). Closing is idempotent.
    """

    def __init__(
        self,
        steps: Mapping[StepName, Step],
        *,
        engine: AsyncEngine | None = None,
        http_client: httpx.AsyncClient | None = None,
        grobid: GrobidClient | None = None,
    ) -> None:
        super().__init__(steps)
        self._engine = engine
        self._http_client = http_client
        self._grobid = grobid
        self._closed = False

    async def aclose(self) -> None:
        """Close the resources ``build_steps`` created (shared HTTP client, GROBID client,
        engine). Never touches injected collaborators. Safe to call more than once."""
        if self._closed:
            return
        self._closed = True
        if self._http_client is not None:
            await self._http_client.aclose()
        if self._grobid is not None:
            aclose = getattr(self._grobid, "aclose", None)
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
) -> StepRegistry:
    """Build the step registry: ``resolve``, ``pdf_search``, ``parse``, ``explore`` (real) and
    ``analyze`` (no-op until T21a).

    No required arguments: production collaborators come from ``get_settings()`` — a
    sessionmaker over the Postgres repos, ``build_sources(...)`` with those repos, the GROBID
    client from ``settings.grobid_url``, and the blob store from ``settings``. The engine, the
    shared HTTP client and the GROBID client created here are owned by the returned
    :class:`StepRegistry` and closed by its :meth:`StepRegistry.aclose` (the worker calls it on
    shutdown). Tests pass fakes via the keyword arguments; injected collaborators are not
    closed. When the source clients are injected and ``grobid`` is not, no GROBID client is
    built and the parse step skips parsing (see the module docstring).
    """
    settings = settings if settings is not None else get_settings()
    engine: AsyncEngine | None = None
    if sessionmaker is None:
        engine = create_engine(settings)
        sessionmaker = create_sessionmaker(engine)
    http_client: httpx.AsyncClient | None = None
    owned_grobid: GrobidClient | None = None
    if clients is None or pdf_candidates is None:
        cache, rate_limiter, breaker = build_pg_repos(sessionmaker)
        built = build_sources(settings, cache=cache, rate_limiter=rate_limiter, breaker=breaker)
        http_client = built.http_client
        if clients is None:
            clients = {client.name: client for client in built.all_clients()}
        if pdf_candidates is None:
            pdf_candidates = built.pdf_candidates
        if grobid is None:
            owned_grobid = build_grobid_client(settings)
            grobid = owned_grobid
    if blob_store is None:
        blob_store = create_blob_store(settings)
    # The parse step runs only when a GROBID client is configured: the full build above always
    # builds one; a build with injected source collaborators and no ``grobid`` argument keeps the
    # sprint-1 NoopStep placeholder for ``parse`` (tests that do not exercise parsing).
    parse_step: Step = (
        ParseStep(grobid=grobid, blob_store=blob_store)
        if grobid is not None
        else NoopStep(StepName.PARSE)
    )
    return StepRegistry(
        {
            StepName.RESOLVE: ResolveStep(clients=clients, settings=settings),
            StepName.PDF_SEARCH: PdfSearchStep(
                pdf_candidates=pdf_candidates, blob_store=blob_store, settings=settings
            ),
            StepName.PARSE: parse_step,
            StepName.ANALYZE: NoopStep(StepName.ANALYZE),
            StepName.EXPLORE: ExploreStep(clients=clients),
        },
        engine=engine,
        http_client=http_client,
        grobid=owned_grobid,
    )
