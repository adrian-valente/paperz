"""Sprint-1 pipeline steps (design §5, §6.7; T7): ``resolve``, ``pdf_search``, ``explore``.

``parse`` and ``analyze`` stay :class:`~paperz.pipeline.base.NoopStep` in sprint 1, so sprint 2
can plug them in without touching the queue.

:func:`build_steps` exposes the steps for the worker (``paperz.queue.registry`` loads it with no
arguments). With no arguments it builds its collaborators from :func:`get_settings`: a
sessionmaker for the Postgres repos (:func:`~paperz.core.source_repos.build_pg_repos`),
:func:`~paperz.sources.build_sources` on those repos (which also provides the
:class:`~paperz.contracts.sources.PdfCandidateProvider`), and
:func:`~paperz.core.blobstore.create_blob_store`. Tests inject fakes (``contracts.fakes``)
through the keyword arguments instead.
"""

from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.blobstore import BlobStore
from paperz.contracts.domain import SourceName
from paperz.contracts.pipeline import Step, StepName
from paperz.contracts.sources import PdfCandidateProvider, SourceClient
from paperz.core.blobstore import create_blob_store
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import build_pg_repos
from paperz.pipeline.base import NoopStep
from paperz.pipeline.steps.explore import ExploreStep
from paperz.pipeline.steps.pdf_search import PdfSearchStep
from paperz.pipeline.steps.resolve import ResolveStep
from paperz.sources import build_sources

__all__ = [
    "ExploreStep",
    "PdfSearchStep",
    "ResolveStep",
    "build_steps",
]


def build_steps(
    *,
    settings: Settings | None = None,
    sessionmaker: async_sessionmaker[AsyncSession] | None = None,
    clients: Mapping[SourceName, SourceClient] | None = None,
    pdf_candidates: PdfCandidateProvider | None = None,
    blob_store: BlobStore | None = None,
) -> dict[StepName, Step]:
    """Build the sprint-1 step registry: ``resolve``, ``pdf_search``, ``explore`` (real) and
    ``parse``/``analyze`` (no-ops).

    No required arguments: production collaborators come from ``get_settings()`` — a
    sessionmaker over the Postgres repos, ``build_sources(...)`` with those repos, and the blob
    store from ``settings``. (The engine created here lives as long as the worker process; the
    worker builds the steps once at startup.) Tests pass fakes via the keyword arguments.
    """
    settings = settings if settings is not None else get_settings()
    if sessionmaker is None:
        engine = create_engine(settings)
        sessionmaker = create_sessionmaker(engine)
    if clients is None or pdf_candidates is None:
        cache, rate_limiter, breaker = build_pg_repos(sessionmaker)
        built = build_sources(settings, cache=cache, rate_limiter=rate_limiter, breaker=breaker)
        if clients is None:
            clients = {client.name: client for client in built.all_clients()}
        if pdf_candidates is None:
            pdf_candidates = built.pdf_candidates
    if blob_store is None:
        blob_store = create_blob_store(settings)
    return {
        StepName.RESOLVE: ResolveStep(clients=clients, settings=settings),
        StepName.PDF_SEARCH: PdfSearchStep(
            pdf_candidates=pdf_candidates, blob_store=blob_store, settings=settings
        ),
        StepName.PARSE: NoopStep(StepName.PARSE),
        StepName.ANALYZE: NoopStep(StepName.ANALYZE),
        StepName.EXPLORE: ExploreStep(clients=clients),
    }
