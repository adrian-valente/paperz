"""Record HTTP fixtures from the live external sources.

This is the **only** place in paperz that talks to the live network; tests never do. Run it by
hand from ``backend/``:

    uv run python -m paperz.devtools.record_fixtures [--out tests/fixtures] [--only CASE ...]

Each case performs exactly the calls the production clients make (through the real rate
limiter, with real sleeps, so we stay inside every source's published limits) and writes every
2xx response to ``<out>/<source>/<slug>.json`` as a fixture envelope:

    {"request": {"method", "url"},
     "response": {"status", "content_type", "body"},
     "note": "recorded live ..."}

URLs are scrubbed of email/api-key query parameters before writing and headers (which carry the
S2 API key) are never recorded, so fixtures cannot leak secrets (design §13.1).

Semantic Scholar is used unauthenticated (no key available here); its unauthenticated limits
are shared per IP, so the shared-IP 429s are absorbed by the normal backoff — the recorder
raises the circuit-breaker threshold so a burst of 429s does not abort the run.

Unpaywall requires a contact email: its case runs only when ``PAPERZ_CONTACT_EMAIL`` is set
(pass it in the environment for the recording run; it is scrubbed from what gets written).

``--only`` re-records some cases and merges them into the existing ``manifest.json``.
"""

import argparse
import asyncio
import hashlib
import json
import re
import sys
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from paperz.contracts.domain import SourceName
from paperz.contracts.fakes import (
    InMemoryCacheRepo,
    InMemoryCircuitBreakerRepo,
    InMemoryRateLimitRepo,
)
from paperz.contracts.sources import Identifier, IdKind
from paperz.core.http import SourceHttpClient, create_http_client, scrub_url
from paperz.core.ratelimit import CACHE_TTL_S, RATE_LIMITS, RateLimitSpec, pubmed_rate
from paperz.core.settings import Settings
from paperz.sources.arxiv import ArxivClient
from paperz.sources.biorxiv import BiorxivClient
from paperz.sources.crossref import CrossrefClient
from paperz.sources.pubmed import PubMedClient
from paperz.sources.semantic_scholar import SemanticScholarClient
from paperz.sources.unpaywall import UnpaywallClient

DEFAULT_OUT = Path(__file__).resolve().parents[2] / "tests" / "fixtures"

# Generous threshold: unauthenticated S2 from a shared IP answers 429 a lot; backoff handles it.
RECORD_BREAKER_THRESHOLD = 1000
MAX_BODY_CHARS = 2_000_000


class FixtureRecorder:
    """Writes one JSON envelope per live 2xx response, grouped by case in the manifest."""

    def __init__(self, out: Path) -> None:
        self.out = out
        self.recorded_at = datetime.now(UTC).isoformat(timespec="seconds")
        self.manifest: dict[str, Any] = {
            "recorded_at": self.recorded_at,
            "recorded_by": "paperz.devtools.record_fixtures (live network, by hand only)",
            "cases": {},
        }
        self._case: str | None = None
        self._files: list[str] = []

    def begin_case(self, name: str, description: str) -> None:
        self._case = name
        self._files = []
        self.manifest["cases"][name] = {"description": description, "files": self._files}

    def end_case(self) -> None:
        self._case = None

    def hook(self, source: SourceName) -> Callable[[str, str, httpx.Response], None]:
        def on_fetch(method: str, url: str, response: httpx.Response) -> None:
            if not 200 <= response.status_code < 300:
                return  # error paths are mocked inline in tests, not recorded
            body = response.text
            if len(body) > MAX_BODY_CHARS:
                raise RuntimeError(f"refusing to record oversized body ({len(body)} chars): {url}")
            safe_url = scrub_url(url)
            slug = self._slug(method, safe_url)
            rel = f"{source}/{slug}"
            path = self.out / source / slug
            path.parent.mkdir(parents=True, exist_ok=True)
            envelope = {
                "request": {"method": method.upper(), "url": safe_url},
                "response": {
                    "status": response.status_code,
                    "content_type": response.headers.get("content-type"),
                    "body": body,
                },
                "note": f"recorded live {self.recorded_at} by paperz.devtools.record_fixtures",
            }
            path.write_text(json.dumps(envelope, indent=2) + "\n")
            self._files.append(rel)
            print(f"  recorded {rel} ({response.status_code}, {len(body)} chars)")

        return on_fetch

    @staticmethod
    def _slug(method: str, url: str) -> str:
        parts = urlsplit(url)
        raw = f"{method.upper()} {parts.netloc}{parts.path}?{parts.query}"
        readable = re.sub(r"[^A-Za-z0-9]+", "_", raw).strip("_")
        digest = hashlib.sha1(raw.encode()).hexdigest()[:8]
        return f"{readable[:90]}_{digest}.json"

    def write_manifest(self, *, merge: bool = False) -> None:
        """Write ``manifest.json``; with ``merge``, keep cases recorded by earlier runs."""
        self.out.mkdir(parents=True, exist_ok=True)
        path = self.out / "manifest.json"
        manifest = self.manifest
        if merge and path.exists():
            previous = json.loads(path.read_text())
            manifest = {**self.manifest, "cases": {**previous["cases"], **self.manifest["cases"]}}
        path.write_text(json.dumps(manifest, indent=2) + "\n")


class Clients:
    """The six source clients, wired like ``paperz.sources.build_sources`` plus recording hooks."""

    def __init__(self, settings: Settings, recorder: FixtureRecorder) -> None:
        self.http = create_http_client(settings)
        cache: InMemoryCacheRepo = InMemoryCacheRepo()
        limiter: InMemoryRateLimitRepo = InMemoryRateLimitRepo()
        breaker: InMemoryCircuitBreakerRepo = InMemoryCircuitBreakerRepo()

        def make_http(source: SourceName, rate: RateLimitSpec) -> SourceHttpClient:
            return SourceHttpClient(
                source,
                self.http,
                cache=cache,
                rate_limiter=limiter,
                breaker=breaker,
                rate=rate,
                cache_ttl_s=CACHE_TTL_S[source],
                on_fetch=recorder.hook(source),
                breaker_threshold=RECORD_BREAKER_THRESHOLD,
            )

        self.s2 = SemanticScholarClient(
            make_http(SourceName.S2, RATE_LIMITS[SourceName.S2]),
            api_key=settings.s2_api_key,
        )
        self.crossref = CrossrefClient(
            make_http(SourceName.CROSSREF, RATE_LIMITS[SourceName.CROSSREF]),
            contact_email=settings.contact_email,
        )
        self.arxiv = ArxivClient(make_http(SourceName.ARXIV, RATE_LIMITS[SourceName.ARXIV]))
        self.biorxiv = BiorxivClient(make_http(SourceName.BIORXIV, RATE_LIMITS[SourceName.BIORXIV]))
        ncbi_key = settings.ncbi_api_key.get_secret_value() if settings.ncbi_api_key else None
        self.pubmed = PubMedClient(
            make_http(SourceName.PUBMED, pubmed_rate(ncbi_key)),
            email=settings.contact_email,
            api_key=ncbi_key,
        )
        self.unpaywall = UnpaywallClient(
            make_http(SourceName.UNPAYWALL, RATE_LIMITS[SourceName.UNPAYWALL]),
            email=settings.contact_email,
        )


# --- the six fixture papers -------------------------------------------------
# 1. arXiv-only: "Attention Is All You Need" (Vaswani et al., 2017).
ARXIV_ATTENTION = "1706.03762"
# 2. DOI + arXiv: "Nanometer scale thermometry in a living cell" (Nature 2014; arXiv:1304.1068).
DOI_PLUS_ARXIV = "10.1038/nature12373"
ARXIV_PLUS_DOI = "1304.1068"
# 3. bioRxiv preprint later published in eLife.
DOI_BIORXIV_PUBLISHED = "10.1101/2020.04.28.066217"
# 4. PubMed/PMC open access: "SARS-CoV-2 Cell Entry Depends on ACE2 and TMPRSS2" (Cell 2020).
PMID_TMPRSS2 = "32142651"
PMCID_TMPRSS2 = "PMC7102627"
# 5. Paywalled, no OA copy: "Gene expression divergence recapitulates the developmental
#    hourglass model" (Nature 2010); S2 reports openAccessPdf CLOSED with an empty url.
DOI_PAYWALLED = "10.1038/nature09634"
# 6. 40+ references: BERT (arXiv:1810.04805) reference list, paginated.
ARXIV_BERT = "1810.04805"


def _id(kind: IdKind, value: str) -> Identifier:
    return Identifier(kind=kind, value=value)


async def case_arxiv_only(c: Clients) -> None:
    await c.arxiv.get_paper(_id(IdKind.ARXIV, ARXIV_ATTENTION))
    await c.s2.get_paper(_id(IdKind.ARXIV, ARXIV_ATTENTION))
    refs = await c.s2.get_references(_id(IdKind.ARXIV, ARXIV_ATTENTION))
    print(f"  attention references: {len(refs or [])}")


async def case_doi_plus_arxiv(c: Clients) -> None:
    await c.crossref.get_paper(_id(IdKind.DOI, DOI_PLUS_ARXIV))
    await c.s2.get_paper(_id(IdKind.DOI, DOI_PLUS_ARXIV))
    await c.arxiv.get_paper(_id(IdKind.ARXIV, ARXIV_PLUS_DOI))
    batch = await c.s2.get_papers(
        [_id(IdKind.DOI, DOI_PLUS_ARXIV), _id(IdKind.ARXIV, ARXIV_ATTENTION)]
    )
    print(f"  batch results: {[p is not None for p in batch]}")


async def case_biorxiv_published(c: Clients) -> None:
    paper = await c.biorxiv.get_paper(_id(IdKind.DOI, DOI_BIORXIV_PUBLISHED))
    print(f"  biorxiv paper: {paper and paper.title!r}")


async def case_pubmed_pmc_oa(c: Clients) -> None:
    paper = await c.pubmed.get_paper(_id(IdKind.PMID, PMID_TMPRSS2))
    print(f"  pubmed paper: {paper and paper.title!r}, pmcid={paper and paper.ids.pmcid}")
    by_pmcid = await c.pubmed.get_paper(_id(IdKind.PMCID, PMCID_TMPRSS2))
    print(f"  by pmcid: {by_pmcid and by_pmcid.title!r}")
    print(f"  pmcid pdf candidates: {by_pmcid and by_pmcid.pdf_candidates}")


async def case_paywalled_no_oa(c: Clients) -> None:
    crossref_paper = await c.crossref.get_paper(_id(IdKind.DOI, DOI_PAYWALLED))
    s2_paper = await c.s2.get_paper(_id(IdKind.DOI, DOI_PAYWALLED))
    print(f"  crossref: {crossref_paper and crossref_paper.title!r}")
    print(f"  s2 openAccessPdf candidates: {s2_paper and s2_paper.pdf_candidates}")


async def case_unpaywall(c: Clients) -> None:
    oa = await c.unpaywall.get_paper(_id(IdKind.DOI, DOI_PLUS_ARXIV))
    print(f"  unpaywall OA candidates: {oa and [p.url for p in oa.pdf_candidates]}")
    closed = await c.unpaywall.get_paper(_id(IdKind.DOI, DOI_PAYWALLED))
    print(f"  unpaywall paywalled candidates: {closed and closed.pdf_candidates}")


async def case_many_references(c: Clients) -> None:
    refs = await c.s2.get_references(_id(IdKind.ARXIV, ARXIV_BERT))
    print(f"  BERT references: {len(refs or [])}")
    if not refs or len(refs) < 40:
        raise RuntimeError(
            f"expected >= 40 references for the many-references case, got {len(refs or [])}"
        )


CASES: dict[str, tuple[str, Callable[[Clients], Awaitable[None]]]] = {
    "arxiv_only": (
        "Attention Is All You Need — arXiv only (arXiv API + S2 by arXiv id + refs)",
        case_arxiv_only,
    ),
    "doi_plus_arxiv": (
        "Nanometer scale thermometry (Nature 2014) — Crossref + S2 by DOI, arXiv 1304.1068",
        case_doi_plus_arxiv,
    ),
    "biorxiv_published": (
        "bioRxiv preprint 10.1101/2020.04.28.066217 later published in eLife",
        case_biorxiv_published,
    ),
    "pubmed_pmc_oa": (
        "SARS-CoV-2 cell entry (Cell 2020) — PubMed esummary/efetch + PMC OA lookup",
        case_pubmed_pmc_oa,
    ),
    "paywalled_no_oa": (
        "Gene expression hourglass (Nature 2010) — paywalled, no OA copy",
        case_paywalled_no_oa,
    ),
    "many_references": (
        "BERT (arXiv:1810.04805) — S2 reference list with 40+ entries, paginated",
        case_many_references,
    ),
    "unpaywall": (
        "Unpaywall v2 for the OA (nature12373) and paywalled (nature09634) DOIs; needs an email",
        case_unpaywall,
    ),
}


async def patient_call(fn: Callable[[], Awaitable[Any]], *, what: str, tries: int = 10) -> Any:
    """Call ``fn``, waiting out S2's shared-IP 429s between attempts.

    The unauthenticated S2 quota is shared by every user of this IP, so a single logical call
    can exhaust its 6 internal attempts while the pool is saturated. Waiting a minute between
    whole-call retries gets through; already-recorded URLs are served from the cache and are
    not re-requested.
    """
    from paperz.contracts.sources import SourceUnavailable

    for attempt in range(1, tries + 1):
        try:
            return await fn()
        except SourceUnavailable as exc:
            if attempt == tries:
                raise
            print(f"  {what}: {exc}; waiting 60 s before retry {attempt}/{tries}")
            await asyncio.sleep(60)


async def amain(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--only", nargs="*", choices=sorted(CASES), default=None)
    args = parser.parse_args(argv)

    settings = Settings()
    if settings.contact_email:
        print("note: PAPERZ_CONTACT_EMAIL is set; recorded URLs are scrubbed of it anyway")
    recorder = FixtureRecorder(args.out)
    clients = Clients(settings, recorder)
    try:
        for name, (description, fn) in CASES.items():
            if args.only and name not in args.only:
                continue
            if name == "unpaywall" and not settings.contact_email:
                print("case unpaywall: skipped (PAPERZ_CONTACT_EMAIL not set)")
                continue
            print(f"case {name}: {description}")
            recorder.begin_case(name, description)

            async def run_case(fn: Callable[[Clients], Awaitable[None]] = fn) -> None:
                await fn(clients)

            await patient_call(run_case, what=name)
            recorder.end_case()
    finally:
        recorder.write_manifest(merge=bool(args.only))
        await clients.http.aclose()
    print(f"fixtures written to {args.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(amain(argv if argv is not None else sys.argv[1:]))


if __name__ == "__main__":
    raise SystemExit(main())
