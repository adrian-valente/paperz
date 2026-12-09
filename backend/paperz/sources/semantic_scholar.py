"""Semantic Scholar Graph API client (design §6.1-§6.2, license obligations §13.1).

S2 is the primary metadata and reference source. The API key, when configured, is sent in the
``x-api-key`` header only: it never appears in a URL, so it can never leak into a cache key,
a fixture or a log line. When a key is configured the client **never** falls back to
unauthenticated requests (license §5.1): a 401/403 is a permanent :class:`SourceError`, not a
retry.

**Rate/breaker behaviour (T26).** S2's key observes a ~55-60% HTTP 429 rate *regardless of pace*
(live run, 2026-11-27), so the client's bucket rate is AIMD-adapted (see
:mod:`paperz.core.ratelimit`): every 429 halves the shared rate down to a floor, every 2xx adds a
small step up to the configured max (:data:`~paperz.core.ratelimit.RATE_LIMITS` ``s2`` = 0.8
req/s — never above the key's 1 req/s, license §5.1), and the rate is shared across processes
through the ``rate_limit_buckets`` row. 429s are throttling, not outages, so they do not count
towards the circuit breaker (which would otherwise trip constantly at that rate); repeated hard
failures (5xx, timeouts) still open it, and an open breaker makes every call raise
:class:`SourceUnavailable` so the pipeline defers. There is never a fallback to unauthenticated
requests when a key is configured (license §5.1): a 401/403 stays a permanent :class:`SourceError`.

**Batching (B1).** To keep the request volume low (S2 throttles hard, license §5.1), every
multi-id lookup goes to ``POST /paper/batch`` with the ``references.*`` sub-fields requested, so
one batch call returns each paper *with its reference list embedded* — no separate
``GET /paper/{id}/references`` per paper. Requests are chunked to ``batch_size`` ids (default
:data:`DEFAULT_BATCH_SIZE`, at most :data:`BATCH_MAX_IDS`, S2's hard limit). ``references`` may
come back ``null`` (elided) or the list may be truncated relative to ``referenceCount``; both are
parsed robustly (the live result gets ``[]``) but are **not** cached as full entries, so the
``GET /paper/{id}/references`` fallback still fires for them. Unknown ids come back as ``null``
entries and map to ``None``.

**"No valid paper ids given" (F1).** ``POST /paper/batch`` answers
``400 {"error": "No valid paper ids given"}`` when **none** of the requested ids is known to S2
(unknown ids in a *mixed* batch come back as ``null`` entries). That 400 is a "not found" answer
for the whole batch, not an error: :func:`_is_no_valid_ids_error` detects it (case-insensitive
substring match on the body's ``error`` field) and the client returns all-``None`` results
**without caching them** — the 400 only says that none of the batch's ids was known, so a later
request for one of them must still be able to succeed (unlike a 404 or a ``null`` entry in a
200 response, which are definitive per-id answers and *are* negative-cached). Any other 400
stays a permanent :class:`SourceError`; 429/5xx handling is unchanged.

**Per-identifier cache (B1).** With a :class:`~paperz.contracts.repos.CacheRepo` injected, every
``SourcePaper`` obtained from S2 is stored under per-identifier keys (``s2:paper:<kind>:<value>``)
for **all** its ids, and each of its embedded references is stored as a reference-only entry under
the reference's own ids. ``get_paper`` / ``get_papers`` / ``get_references`` serve from that cache
before doing any HTTP (S2 TTL from ``CACHE_TTL_S``). Keys contain identifiers only, never secrets.
Cache entries are never downgraded: a reference-only stub (or an elided/truncated marker, stored
with ``references=None``) never overwrites an entry that carries a reference list, and reads prefer
a full entry across all of a paper's ids. ``get_papers`` only accepts entries that carry a
reference list. :meth:`SemanticScholarClient.cached_paper` is a pure cache read (no HTTP) used by
the PDF-candidate provider to get S2's ``openAccessPdf``.

**Title search (PR "resolve unresolved references").** :meth:`SemanticScholarClient.search_match`
calls ``GET /paper/search/match?query=...`` — S2's single best match for a free-text title query
(404 when there is none) — to resolve raw citations whose paper S2's reference list did not carry
an id for. It goes through the same HTTP layer (AIMD rate limiter, response cache, breaker), and a
found paper is stored in the per-identifier cache as a not-full entry.
"""

import json
import logging
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

import httpx
from pydantic import SecretStr

from paperz.contracts.domain import SourceName
from paperz.contracts.repos import CachedResponse, CacheRepo
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    PdfCandidate,
    SourceAuthor,
    SourceError,
    SourcePaper,
    SourceRef,
)
from paperz.core.http import SourceHttpClient, scrub_url, utcnow
from paperz.core.ratelimit import CACHE_TTL_S
from paperz.sources.base import BaseSourceClient

logger = logging.getLogger(__name__)

BASE_URL = "https://api.semanticscholar.org/graph/v1"

PAPER_FIELDS = (
    "title,authors,year,venue,abstract,externalIds,openAccessPdf,url,publicationDate,referenceCount"
)
#: ``POST /paper/batch`` field list: the plain paper fields plus the embedded reference list.
#: Citation ``contexts``/``intents`` only exist on the ``/references`` endpoint, so they are
#: deliberately not requested here (sprint 1 stores what is available; sprint 2 gets contexts
#: from GROBID).
BATCH_FIELDS = (
    PAPER_FIELDS + ",references.paperId,references.externalIds,references.title,"
    "references.year,references.authors"
)
REFERENCE_FIELDS = "title,authors,year,venue,externalIds,isInfluential,contexts,intents"

BATCH_MAX_IDS = 500
"""S2's hard limit on ids per ``POST /paper/batch`` request."""

DEFAULT_BATCH_SIZE = 100
"""Default ids per batch request (configurable per client, clamped to [1, :data:`BATCH_MAX_IDS`]).

Below S2's 500-id maximum on purpose: every result embeds its full reference list, and S2 caps
the size of a single response, so 500 papers with references risks oversized responses. A
typical paper's prefetch (one id per cited paper) still fits in one request."""

REFERENCES_PAGE_SIZE = 100

#: S2's ``GET /paper/search/match`` — the single best-matching paper for a free-text query
#: (used to resolve raw citations by title, PR "resolve unresolved references"): 404 when S2 has
#: no match. The response is one plain paper object (same shape as ``GET /paper/{id}``), not a
#: paginated wrapper.
SEARCH_MATCH_PATH = "/paper/search/match"

#: S2's ``POST /paper/batch`` error body when **none** of the requested ids is known (matched
#: case-insensitively as a substring of the ``error`` field). Unknown ids in a mixed batch come
#: back as ``null`` entries instead, so this 400 means "every id in the batch is unknown".
NO_VALID_IDS_ERROR = "no valid paper ids given"


def _is_no_valid_ids_error(response: httpx.Response) -> bool:
    """Whether ``response`` is S2's 400 "No valid paper ids given" — a *not found* answer for the
    whole batch, not a client error. Any other 400 (or a non-JSON body) is not matched."""
    if response.status_code != 400:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    error = body.get("error") if isinstance(body, dict) else None
    return isinstance(error, str) and NO_VALID_IDS_ERROR in error.lower()


Clock = Callable[[], datetime]

# Identifier kinds the Graph API accepts as ``/paper/{id}`` path prefixes.
ID_PREFIX: dict[IdKind, str] = {
    IdKind.DOI: "DOI:",
    IdKind.ARXIV: "arXiv:",
    IdKind.S2: "",
    IdKind.PMID: "PMID:",
    IdKind.PMCID: "PMC:",
}


def _paper_id(identifier: Identifier) -> str:
    prefix = ID_PREFIX.get(identifier.kind)
    if prefix is None:
        raise SourceError(SourceName.S2, f"unsupported identifier kind {identifier.kind}")
    return f"{prefix}{identifier.value}"


def _pmcid(value: Any) -> str | None:
    """Normalize S2's PMC id: the API reports ``PubMedCentral`` as the bare number (``4221854``),
    while other sources use ``PMCID`` with the prefix."""
    if not isinstance(value, str) or not value:
        return None
    if value.isdigit():
        return f"PMC{value}"
    return value.upper() if value.upper().startswith("PMC") else value


def _external_ids(data: dict[str, Any]) -> ExternalIds:
    ext = data.get("externalIds") or {}
    doi = ext.get("DOI")
    return ExternalIds(
        doi=doi.lower() if isinstance(doi, str) else None,
        arxiv_id=ext.get("ArXiv") if isinstance(ext.get("ArXiv"), str) else None,
        s2_id=data.get("paperId") if isinstance(data.get("paperId"), str) else None,
        pmid=ext.get("PubMed") if isinstance(ext.get("PubMed"), str) else None,
        pmcid=_pmcid(ext.get("PMCID") or ext.get("PubMedCentral")),
    )


def _authors(data: list[Any]) -> list[SourceAuthor]:
    authors = []
    for author in data or []:
        name = author.get("name")
        if not isinstance(name, str):
            continue
        author_id = author.get("authorId")
        authors.append(
            SourceAuthor(name=name, s2_author_id=author_id if isinstance(author_id, str) else None)
        )
    return authors


def _pdf_candidate(data: dict[str, Any]) -> PdfCandidate | None:
    oa = data.get("openAccessPdf")
    # CLOSED papers carry an empty url; only a real URL is a downloadable candidate.
    if not isinstance(oa, dict) or not oa.get("url"):
        return None
    license_ = oa.get("license")
    return PdfCandidate(
        url=oa["url"],
        source=SourceName.S2,
        license=license_ if isinstance(license_, str) else None,
    )


def _publication_date(data: dict[str, Any]) -> date | None:
    raw = data.get("publicationDate")
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _embedded_references(data: dict[str, Any]) -> list[SourceRef] | None:
    """The paper's embedded reference list (``references.*`` sub-fields of a batch response).

    ``None`` when the response did not request/return the field at all; ``[]`` when S2 elided the
    references (``"references": null``) or the payload is not a list — both are parsed without
    failing the call (the live run hit ``references: null``). Note that an elided list is
    indistinguishable from a real empty list in the returned ``SourcePaper``; use
    :func:`_entry_is_full` to tell them apart for caching (elided/truncated entries must not be
    cached as full, or the ``/references`` fallback would be blocked for the whole TTL).
    """
    if "references" not in data:
        return None
    value = data["references"]
    if value is None:
        return []
    if not isinstance(value, list):
        logger.warning("s2: non-list references payload for paper, treating as empty")
        return []
    return [_to_source_ref(item) for item in value if isinstance(item, dict)]


def _entry_is_full(data: dict[str, Any], paper: SourcePaper) -> bool:
    """Whether a batch entry may be cached as a *full* record (one that carries its reference
    list). ``False`` when the ``references`` field is absent, ``null`` (elided by S2), malformed,
    or clearly truncated (``len(references) < referenceCount``) — those must be stored with
    ``references=None`` so :meth:`SemanticScholarClient.get_references` falls back to the
    ``/paper/{id}/references`` endpoint, as sprint 1 did."""
    if "references" not in data:
        return False
    raw = data["references"]
    if not isinstance(raw, list):  # None (elided) or malformed
        return False
    refs = paper.references
    if refs is None:
        return False
    truncated = paper.reference_count is not None and len(refs) < paper.reference_count
    return not truncated  # truncated lists are not full entries


def _to_source_paper(data: dict[str, Any]) -> SourcePaper:
    title = data.get("title")
    venue = data.get("venue")
    abstract = data.get("abstract")
    url = data.get("url")
    year = data.get("year")
    ref_count = data.get("referenceCount")
    candidate = _pdf_candidate(data)
    return SourcePaper(
        source=SourceName.S2,
        ids=_external_ids(data),
        title=title if isinstance(title, str) else None,
        authors=_authors(data.get("authors") or []),
        year=year if isinstance(year, int) else None,
        publication_date=_publication_date(data),
        venue=venue if isinstance(venue, str) and venue else None,
        abstract=abstract if isinstance(abstract, str) else None,
        landing_url=url if isinstance(url, str) else None,
        pdf_candidates=[candidate] if candidate else [],
        references=_embedded_references(data),
        reference_count=ref_count if isinstance(ref_count, int) else None,
    )


def _to_source_ref(item: dict[str, Any]) -> SourceRef:
    # The /references endpoint wraps each paper in a "citedPaper" object with contexts and
    # intents at the top level; an embedded reference (batch "references.*") is the bare paper
    # object, without contexts/intents.
    cited = item.get("citedPaper")
    data: dict[str, Any] = cited if isinstance(cited, dict) else item
    ext = data.get("externalIds") or {}
    doi = ext.get("DOI")
    authors = [a.get("name", "") for a in data.get("authors") or [] if a.get("name")]
    title = data.get("title")
    year = data.get("year")
    contexts = item.get("contexts") or []
    intents = item.get("intents") or []
    influential = item.get("isInfluential")
    return SourceRef(
        ids=ExternalIds(
            doi=doi.lower() if isinstance(doi, str) else None,
            arxiv_id=ext.get("ArXiv") if isinstance(ext.get("ArXiv"), str) else None,
            s2_id=data.get("paperId") if isinstance(data.get("paperId"), str) else None,
            pmid=ext.get("PubMed") if isinstance(ext.get("PubMed"), str) else None,
            pmcid=_pmcid(ext.get("PMCID") or ext.get("PubMedCentral")),
        ),
        title=title if isinstance(title, str) else None,
        year=year if isinstance(year, int) else None,
        authors=[a for a in authors if a],
        contexts=[c for c in contexts if isinstance(c, str)],
        intents=[i for i in intents if isinstance(i, str)],
        is_influential=influential if isinstance(influential, bool) else None,
    )


def _paper_key(identifier: Identifier) -> str:
    """Per-identifier cache key for a paper record. Identifiers only — never a secret (§13.1)."""
    return f"s2:paper:{identifier.kind.value}:{identifier.value}"


def _refs_key(identifier: Identifier) -> str:
    """Per-identifier cache key for a reference list fetched from ``/references``."""
    return f"s2:refs:{identifier.kind.value}:{identifier.value}"


def _chunks(count: int, size: int) -> int:
    """How many requests of at most ``size`` ids ``count`` ids take."""
    return -(-count // size)


def _encode(value: Any) -> str:
    """Serialize a cached value (``SourcePaper``, ``list[SourceRef]`` or ``None``) to JSON."""
    if value is None:
        return "null"
    if isinstance(value, list):
        return json.dumps([item.model_dump(mode="json") for item in value])
    return json.dumps(value.model_dump(mode="json"))


def _decode_paper(cached: CachedResponse) -> SourcePaper | None:
    payload = json.loads(cached.body)
    return None if payload is None else SourcePaper.model_validate(payload)


def _decode_refs(cached: CachedResponse) -> list[SourceRef] | None:
    payload = json.loads(cached.body)
    if payload is None:
        return None
    return [SourceRef.model_validate(item) for item in payload]


class SemanticScholarClient(BaseSourceClient):
    """``SourceClient`` for the S2 Graph API. Supports DOI, arXiv, S2, PMID and PMCID ids.

    ``get_papers`` uses ``POST /paper/batch`` with embedded references, chunked to
    ``batch_size`` ids per request. When ``cache`` is given, results are additionally stored
    under per-identifier keys and served from there before any HTTP (TTL ``cache_ttl_s``).
    """

    def __init__(
        self,
        http: SourceHttpClient,
        *,
        base_url: str = BASE_URL,
        api_key: SecretStr | None = None,
        cache: CacheRepo | None = None,
        cache_ttl_s: float = CACHE_TTL_S[SourceName.S2],
        batch_size: int = DEFAULT_BATCH_SIZE,
        clock: Clock = utcnow,
    ) -> None:
        super().__init__(http, name=SourceName.S2)
        self._base_url = base_url.rstrip("/")
        # The key is only ever sent as a header; never in a URL (design §13.1).
        self._headers = {"x-api-key": api_key.get_secret_value()} if api_key else None
        self._cache = cache
        self._cache_ttl_s = cache_ttl_s
        self.batch_size = max(1, min(batch_size, BATCH_MAX_IDS))
        self._clock = clock

    def supports(self, identifier: Identifier) -> bool:
        return identifier.kind in ID_PREFIX

    # --- per-identifier cache -----------------------------------------------------

    async def _store(self, key: str, body: str) -> None:
        assert self._cache is not None
        await self._cache.set(
            key,
            CachedResponse(
                status=200,
                body=body,
                content_type="application/json",
                fetched_at=self._clock(),
            ),
            ttl_s=self._cache_ttl_s,
        )

    async def _store_paper_entry(self, key: str, paper: SourcePaper | None) -> None:
        """Store one paper entry under ``key`` — but never downgrade: if the key already holds a
        full entry (one that carries a reference list), a not-full value (a reference-only stub,
        an elided/truncated marker, or a not-found ``null``) is skipped."""
        if self._cache is None:
            return
        existing = await self._cache.get(key)
        if existing is not None:
            existing_paper = _decode_paper(existing)
            existing_full = existing_paper is not None and existing_paper.references is not None
            if existing_full and (paper is None or paper.references is None):
                return  # would downgrade a full entry
        await self._store(key, _encode(paper))

    async def _cache_get(
        self, identifier: Identifier, *, full_only: bool
    ) -> tuple[bool, SourcePaper | None]:
        """Look ``identifier`` up in the per-identifier cache.

        Returns ``(found, paper)``. With ``full_only``, a reference-only or elided/truncated entry
        (stored with ``references=None``) counts as a miss, so the next batch upgrades it to a full
        record.
        """
        if self._cache is None:
            return False, None
        cached = await self._cache.get(_paper_key(identifier))
        if cached is None:
            return False, None
        paper = _decode_paper(cached)
        if full_only and paper is not None and paper.references is None:
            return False, None
        return True, paper

    async def _cache_store_result(
        self, identifier: Identifier, paper: SourcePaper | None, stored: SourcePaper | None
    ) -> None:
        """Store one lookup result: under the requested identifier, and (for a found paper) under
        all of the paper's own identifiers plus a reference-only entry per embedded reference.
        ``stored`` is the cache variant of ``paper`` (with ``references=None`` when the embedded
        list was elided or truncated, so the entry is not full and the ``/references`` fallback
        still fires)."""
        if self._cache is None:
            return
        await self._store_paper_entry(_paper_key(identifier), stored)
        if paper is not None and stored is not None:
            await self._cache_store_paper(paper, stored)

    async def _cache_store_paper(self, paper: SourcePaper, stored: SourcePaper) -> None:
        if self._cache is None:
            return
        # The paper's own ids first (so a self-reference stub below cannot shadow them), then
        # each embedded reference as a reference-only entry under the reference's ids.
        for identifier in paper.ids.identifiers():
            await self._store_paper_entry(_paper_key(identifier), stored)
        for ref in paper.references or []:
            if ref.ids.is_empty():
                continue
            stub = SourcePaper(
                source=SourceName.S2,
                ids=ref.ids,
                title=ref.title,
                authors=[SourceAuthor(name=name) for name in ref.authors],
                year=ref.year,
            )
            for identifier in ref.ids.identifiers():
                await self._store_paper_entry(_paper_key(identifier), stub)

    async def cached_paper(self, ids: ExternalIds) -> SourcePaper | None:
        """The cached ``SourcePaper`` for any of ``ids`` — a pure cache read, no HTTP.

        Prefers an entry that carries a reference list; falls back to a reference-only entry.
        Used by the PDF-candidate provider for S2's ``openAccessPdf``.
        """
        if self._cache is None:
            return None
        partial: SourcePaper | None = None
        for identifier in ids.identifiers():
            found, paper = await self._cache_get(identifier, full_only=False)
            if not found:
                continue
            if paper is not None and paper.references is not None:
                return paper
            if partial is None:
                partial = paper
        return partial

    # --- SourceClient -------------------------------------------------------------

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None:
        self._check_supported(identifier)
        found, paper = await self._cache_get(identifier, full_only=False)
        if found:
            await self._http.record_cache_hit()
            return paper
        response = await self._http.request(
            "GET",
            f"{self._base_url}/paper/{_paper_id(identifier)}",
            params={"fields": PAPER_FIELDS},
            headers=self._headers,
        )
        if response.status_code == 404:
            # A 404 is a definitive per-id "not found": negative-cache it like a null entry.
            await self._cache_store_result(identifier, None, None)
            return None
        if _is_no_valid_ids_error(response):
            # "No valid paper ids given": the id is unknown to S2 — but do NOT negative-cache
            # it here (the 400 covers the whole batch; a later request must be able to succeed).
            return None
        if response.status_code in (401, 403):
            # Never retry without the key: that would circumvent the rate limits (license §5.1).
            raise SourceError(
                SourceName.S2,
                f"HTTP {response.status_code} for paper/{scrub_url(_paper_id(identifier))}: "
                "check PAPERZ_S2_API_KEY",
            )
        if not 200 <= response.status_code < 300:
            raise SourceError(
                SourceName.S2,
                f"HTTP {response.status_code} for paper/{scrub_url(_paper_id(identifier))}",
            )
        data = response.json()
        paper = _to_source_paper(data)
        # A single GET (plain PAPER_FIELDS) carries no reference list: store the not-full variant.
        stored = (
            paper if _entry_is_full(data, paper) else paper.model_copy(update={"references": None})
        )
        await self._cache_store_result(identifier, paper, stored)
        return paper

    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        """Batch lookup with embedded references, chunked to ``batch_size`` ids per request.

        Cache entries that carry a reference list are served without HTTP; the rest are fetched
        with one ``POST /paper/batch`` per chunk. ``None`` entries in the response (unknown ids)
        map to ``None`` results and are negative-cached; a chunk whose every id is unknown comes
        back as the 400 "No valid paper ids given" and also maps to all-``None`` — but is *not*
        cached (see :func:`_is_no_valid_ids_error`).
        """
        for identifier in identifiers:
            self._check_supported(identifier)
        results: list[SourcePaper | None] = [None] * len(identifiers)
        missing: list[int] = []
        for index, identifier in enumerate(identifiers):
            found, paper = await self._cache_get(identifier, full_only=True)
            if found:
                results[index] = paper
            else:
                missing.append(index)
        # Usage: the batch requests the per-identifier cache saved (chunks that were not sent).
        await self._http.record_cache_hit(
            _chunks(len(identifiers), self.batch_size) - _chunks(len(missing), self.batch_size)
        )
        for start in range(0, len(missing), self.batch_size):
            chunk_indices = missing[start : start + self.batch_size]
            chunk = [identifiers[index] for index in chunk_indices]
            response = await self._http.request(
                "POST",
                f"{self._base_url}/paper/batch",
                params={"fields": BATCH_FIELDS},
                json_body={"ids": [_paper_id(i) for i in chunk]},
                headers=self._headers,
            )
            if _is_no_valid_ids_error(response):
                # Every id in this chunk is unknown to S2: all-None results. Not cached — the
                # 400 only states that none of the batch's ids was known, so a later request for
                # one of them must still be able to return a paper (F1 review fix).
                for index in chunk_indices:
                    results[index] = None
                continue
            if not 200 <= response.status_code < 300:
                raise SourceError(
                    SourceName.S2, f"POST /paper/batch -> HTTP {response.status_code}"
                )
            batch = response.json()
            if not isinstance(batch, list) or len(batch) != len(chunk):
                raise SourceError(SourceName.S2, "POST /paper/batch: malformed response")
            for index, item in zip(chunk_indices, batch, strict=True):
                if item is None:
                    results[index] = None
                    await self._cache_store_result(identifiers[index], None, None)
                    continue
                paper = _to_source_paper(item)
                results[index] = paper
                # Elided (null) or truncated (len < referenceCount) embedded lists are parsed
                # into the live result but stored as not-full, so the /references fallback fires.
                stored = (
                    paper
                    if _entry_is_full(item, paper)
                    else paper.model_copy(update={"references": None})
                )
                await self._cache_store_result(identifiers[index], paper, stored)
        return results

    async def search_match(self, query: str, *, fields: str = PAPER_FIELDS) -> SourcePaper | None:
        """``GET /paper/search/match?query=<query>&fields=<fields>`` — the single best-matching
        paper for a free-text (title) query, or ``None`` on 404 (S2 has no match).

        Used to resolve raw citations by title (PR "resolve unresolved references"). Goes
        through the same HTTP layer as every other call, so the AIMD rate limiter, the response
        cache and the circuit breaker all apply. A found paper is stored in the per-identifier
        cache under its own ids as a not-full entry (a search/match response carries no reference
        list), so later ``get_paper`` lookups of the same paper are served without HTTP.
        """
        query = query.strip()
        if not query:
            return None
        response = await self._http.request(
            "GET",
            f"{self._base_url}{SEARCH_MATCH_PATH}",
            params={"query": query, "fields": fields},
            headers=self._headers,
        )
        if response.status_code == 404:
            return None
        if response.status_code in (401, 403):
            # Never retry without the key: that would circumvent the rate limits (license §5.1).
            raise SourceError(
                SourceName.S2,
                f"HTTP {response.status_code} for {SEARCH_MATCH_PATH}: check PAPERZ_S2_API_KEY",
            )
        if not 200 <= response.status_code < 300:
            raise SourceError(
                SourceName.S2,
                f"HTTP {response.status_code} for {SEARCH_MATCH_PATH}?query={query[:120]}",
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise SourceError(SourceName.S2, f"{SEARCH_MATCH_PATH}: invalid JSON ({exc})") from exc
        if isinstance(data, dict) and isinstance(data.get("data"), list):
            # The documented shape: {"data": [{...paper fields..., "matchScore": float}]}.
            data = data["data"][0] if data["data"] else None
        if not isinstance(data, dict) or not data.get("paperId"):
            # Not a paper object (elided/malformed payload): treat as "no match".
            logger.warning("s2: search/match returned a non-paper payload, treating as no match")
            return None
        paper = _to_source_paper(data)
        if self._cache is not None:
            # A search/match response has no reference list: store the not-full variant under
            # the paper's own ids (never downgrades a full entry).
            stored = paper.model_copy(update={"references": None})
            await self._cache_store_paper(paper, stored)
        return paper

    async def get_references(self, identifier: Identifier) -> list[SourceRef] | None:
        """The reference list via ``GET /paper/{id}/references`` (the fallback when a batch's
        embedded list was absent). Served from the per-identifier cache when possible."""
        self._check_supported(identifier)
        if self._cache is not None:
            found, paper = await self._cache_get(identifier, full_only=False)
            if found:
                if paper is None:
                    await self._http.record_cache_hit()
                    return None
                if paper.references is not None:
                    await self._http.record_cache_hit()
                    return paper.references
            cached_refs = await self._cache.get(_refs_key(identifier))
            if cached_refs is not None:
                await self._http.record_cache_hit()
                return _decode_refs(cached_refs)
        references: list[SourceRef] = []
        offset = 0
        while True:
            response = await self._http.request(
                "GET",
                f"{self._base_url}/paper/{_paper_id(identifier)}/references",
                params={
                    "fields": REFERENCE_FIELDS,
                    "limit": str(REFERENCES_PAGE_SIZE),
                    "offset": str(offset),
                },
                headers=self._headers,
            )
            if response.status_code == 404:
                if self._cache is not None:
                    await self._store(_refs_key(identifier), _encode(None))
                return None
            if not 200 <= response.status_code < 300:
                pid = scrub_url(_paper_id(identifier))
                raise SourceError(
                    SourceName.S2,
                    f"HTTP {response.status_code} for references of {pid}",
                )
            data = response.json()
            batch = data.get("data") if isinstance(data, dict) else None
            if not isinstance(batch, list):
                # Not a reference page (elided or malformed payload): treat as "no (more)
                # references" and keep going instead of failing the paper.
                logger.warning(
                    "s2: references of %s: non-list data payload, treating as empty",
                    scrub_url(_paper_id(identifier)),
                )
                break
            references.extend(_to_source_ref(item) for item in batch if isinstance(item, dict))
            if len(batch) < REFERENCES_PAGE_SIZE:
                break
            offset += len(batch)
        if self._cache is not None:
            await self._store(_refs_key(identifier), _encode(references))
        return references
