"""External metadata source clients (design §6.1-§6.3).

``build_sources`` wires the seven clients (Semantic Scholar, Crossref, arXiv, bioRxiv, PubMed,
Unpaywall, DataCite) onto one shared ``httpx.AsyncClient``, each with its own
:class:`SourceHttpClient`
(rate spec + cache TTL from :mod:`paperz.core.ratelimit`). The storage behind cache, rate
limiting and the circuit breaker is injected (``CacheRepo`` / ``RateLimitRepo`` /
``CircuitBreakerRepo``): the Postgres-backed implementations live in
:mod:`paperz.core.source_repos` (``build_pg_repos(sessionmaker)`` returns the trio), the
in-memory fakes from ``paperz.contracts.fakes`` are for tests. The S2 client additionally uses
the ``CacheRepo`` as a per-identifier ``SourcePaper`` cache (batch results with embedded
references are stored under every id of the paper and of its references, so resolve/the
references step/pdf candidates rarely re-ask S2). When the circuit breaker trips, a
``source.paused`` event is
published through the optional ``publish`` callback so the queue view can show the pause
(design §6.2). With a ``usage`` recorder (``PgSourceUsageRecorder`` in production),
every client counts its requests, cache hits and breaker rejections per day and outcome.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

import httpx

from paperz.contracts.domain import SourceName
from paperz.contracts.events import Event, SourcePaused
from paperz.contracts.repos import CacheRepo, CircuitBreakerRepo, RateLimitRepo
from paperz.contracts.sources import PdfCandidateProvider, SourceClient
from paperz.core.http import SourceHttpClient, create_http_client
from paperz.core.ratelimit import CACHE_TTL_S, RATE_LIMITS, RateLimitSpec, pubmed_rate
from paperz.core.settings import Settings
from paperz.core.source_usage import SourceUsageRecorder
from paperz.sources.arxiv import ArxivClient
from paperz.sources.biorxiv import BiorxivClient
from paperz.sources.crossref import CrossrefClient
from paperz.sources.datacite import DataCiteClient
from paperz.sources.pdf_candidates import SourcePdfCandidateProvider
from paperz.sources.pubmed import PubMedClient
from paperz.sources.semantic_scholar import SemanticScholarClient
from paperz.sources.unpaywall import UnpaywallClient

Publish = Callable[[Event], Awaitable[None]]


@dataclass
class SourceClients:
    """All source clients plus the PDF candidate provider, ready for the pipeline."""

    s2: SemanticScholarClient
    crossref: CrossrefClient
    arxiv: ArxivClient
    biorxiv: BiorxivClient
    pubmed: PubMedClient
    unpaywall: UnpaywallClient
    datacite: DataCiteClient
    pdf_candidates: PdfCandidateProvider
    http_client: httpx.AsyncClient

    def all_clients(self) -> list[SourceClient]:
        return [
            self.s2,
            self.crossref,
            self.arxiv,
            self.biorxiv,
            self.pubmed,
            self.unpaywall,
            self.datacite,
        ]

    async def aclose(self) -> None:
        await self.http_client.aclose()


def build_sources(
    settings: Settings,
    *,
    cache: CacheRepo,
    rate_limiter: RateLimitRepo,
    breaker: CircuitBreakerRepo,
    http_client: httpx.AsyncClient | None = None,
    publish: Publish | None = None,
    usage: SourceUsageRecorder | None = None,
) -> SourceClients:
    """Build all clients from ``settings``. Base URLs are overridable per client constructor,
    which is how the mock-sources service is plugged in."""
    client = http_client or create_http_client(settings)

    def make_http(source: SourceName, rate: RateLimitSpec) -> SourceHttpClient:
        async def on_trip(src: SourceName, until: datetime) -> None:
            if publish is not None:
                await publish(SourcePaused(source=src, until=until))

        return SourceHttpClient(
            source,
            client,
            cache=cache,
            rate_limiter=rate_limiter,
            breaker=breaker,
            rate=rate,
            cache_ttl_s=CACHE_TTL_S[source],
            on_trip=on_trip if publish is not None else None,
            usage=usage,
        )

    contact_email = settings.contact_email
    s2_key = settings.s2_api_key
    ncbi_key = settings.ncbi_api_key.get_secret_value() if settings.ncbi_api_key else None

    # The S2 client gets the response cache twice over: the HTTP layer caches raw responses by
    # URL+body, and the client additionally caches parsed SourcePapers per identifier (so batch
    # lookups with embedded references, and the PDF-candidate provider, never re-ask S2).
    s2 = SemanticScholarClient(
        make_http(SourceName.S2, RATE_LIMITS[SourceName.S2]), api_key=s2_key, cache=cache
    )
    crossref = CrossrefClient(
        make_http(SourceName.CROSSREF, RATE_LIMITS[SourceName.CROSSREF]),
        contact_email=contact_email,
    )
    arxiv = ArxivClient(make_http(SourceName.ARXIV, RATE_LIMITS[SourceName.ARXIV]))
    biorxiv = BiorxivClient(make_http(SourceName.BIORXIV, RATE_LIMITS[SourceName.BIORXIV]))
    pubmed = PubMedClient(
        make_http(SourceName.PUBMED, pubmed_rate(ncbi_key)),
        email=contact_email,
        api_key=ncbi_key,
    )
    unpaywall = UnpaywallClient(
        make_http(SourceName.UNPAYWALL, RATE_LIMITS[SourceName.UNPAYWALL]), email=contact_email
    )
    datacite = DataCiteClient(make_http(SourceName.DATACITE, RATE_LIMITS[SourceName.DATACITE]))
    provider = SourcePdfCandidateProvider(s2=s2, unpaywall=unpaywall)
    return SourceClients(
        s2=s2,
        crossref=crossref,
        arxiv=arxiv,
        biorxiv=biorxiv,
        pubmed=pubmed,
        unpaywall=unpaywall,
        datacite=datacite,
        pdf_candidates=provider,
        http_client=client,
    )
