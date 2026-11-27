"""Per-source rate limits and cache TTLs (design §6.2, §13.2).

The limits are enforced through the ``RateLimitRepo`` token bucket, which is shared by all
processes (Postgres-backed once T1 lands; in-memory fakes until then). The values below are the
conservative defaults each source asks for:

- Semantic Scholar: 1 req/s unauthenticated (we never exceed it, with or without a key; license
  §5.1 forbids circumventing the limits, design §13.1).
- arXiv: 1 request per 3 s (arXiv API terms).
- Crossref: polite pool (a ``mailto`` contact is sent); 5 req/s is well under the documented
  polite-pool ceiling.
- Unpaywall: requires an ``email`` parameter; 5 req/s.
- bioRxiv/medRxiv details API: 2 req/s.
- NCBI E-utilities: 3 req/s without a key, 10 req/s with one (design §13.2).
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from paperz.contracts.domain import SourceName
from paperz.contracts.repos import RateLimitRepo


@dataclass(frozen=True)
class RateLimitSpec:
    """Token-bucket parameters for one source."""

    rate_per_s: float
    burst: int

    @property
    def interval_s(self) -> float:
        return 1.0 / self.rate_per_s


NCBI_RATE_WITHOUT_KEY = RateLimitSpec(rate_per_s=3.0, burst=3)
NCBI_RATE_WITH_KEY = RateLimitSpec(rate_per_s=10.0, burst=10)

RATE_LIMITS: dict[SourceName, RateLimitSpec] = {
    # S2 API keys allow 1 request/s; at exactly 1.0 jitter between our clock and theirs made
    # pairs land in the same second and drew 429s (live run, 2026-11-27). Keep a 20% margin.
    SourceName.S2: RateLimitSpec(rate_per_s=0.8, burst=1),
    SourceName.ARXIV: RateLimitSpec(rate_per_s=1.0 / 3.0, burst=1),
    SourceName.CROSSREF: RateLimitSpec(rate_per_s=5.0, burst=5),
    SourceName.UNPAYWALL: RateLimitSpec(rate_per_s=5.0, burst=5),
    SourceName.BIORXIV: RateLimitSpec(rate_per_s=2.0, burst=2),
    # Default until a client is built with the key from settings; see ``pubmed_rate``.
    SourceName.PUBMED: NCBI_RATE_WITHOUT_KEY,
}


def pubmed_rate(ncbi_api_key: str | None) -> RateLimitSpec:
    """NCBI E-utilities: 3 req/s, or 10 req/s with an API key (design §13.2)."""
    return NCBI_RATE_WITH_KEY if ncbi_api_key else NCBI_RATE_WITHOUT_KEY


# How long a successful response may be reused. Preprint servers and arXiv are effectively
# immutable; live services (S2, Crossref, Unpaywall, PubMed) get shorter TTLs.
CACHE_TTL_S: dict[SourceName, float] = {
    SourceName.S2: 7 * 24 * 3600.0,
    SourceName.CROSSREF: 7 * 24 * 3600.0,
    SourceName.ARXIV: 30 * 24 * 3600.0,
    SourceName.BIORXIV: 24 * 3600.0,
    SourceName.PUBMED: 24 * 3600.0,
    SourceName.UNPAYWALL: 24 * 3600.0,
}

Sleep = Callable[[float], Awaitable[None]]


async def acquire_token(
    limiter: RateLimitRepo,
    source: SourceName,
    spec: RateLimitSpec,
    *,
    sleep: Sleep = asyncio.sleep,
) -> None:
    """Block until the source's token bucket grants one token.

    ``RateLimitRepo.acquire`` is non-blocking and returns how long to wait; we sleep that long
    and try again, so every process sharing the bucket converges on the same rate.
    """
    while True:
        wait_s = await limiter.acquire(source, spec.rate_per_s, spec.burst)
        if wait_s <= 0:
            return
        # The epsilon guarantees forward progress: timedelta resolution is 1 us, so sleeping
        # exactly the reported wait can round down to zero (or leave the bucket a hair below
        # 1.0 token) and loop forever with a fake clock.
        await sleep(wait_s + 2e-6)
