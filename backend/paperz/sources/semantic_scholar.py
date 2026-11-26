"""Semantic Scholar Graph API client (design §6.1-§6.2, license obligations §13.1).

S2 is the primary metadata and reference source. The API key, when configured, is sent in the
``x-api-key`` header only: it never appears in a URL, so it can never leak into a cache key,
a fixture or a log line. When a key is configured the client **never** falls back to
unauthenticated requests (license §5.1): a 401/403 is a permanent :class:`SourceError`, not a
retry.
"""

from datetime import date
from typing import Any

from pydantic import SecretStr

from paperz.contracts.domain import SourceName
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
from paperz.core.http import SourceHttpClient, scrub_url
from paperz.sources.base import BaseSourceClient

BASE_URL = "https://api.semanticscholar.org/graph/v1"

PAPER_FIELDS = (
    "title,authors,year,venue,abstract,externalIds,openAccessPdf,url,publicationDate,referenceCount"
)
REFERENCE_FIELDS = "title,authors,year,venue,externalIds,isInfluential,contexts,intents"

BATCH_MAX_IDS = 500
REFERENCES_PAGE_SIZE = 100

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
        reference_count=ref_count if isinstance(ref_count, int) else None,
    )


def _to_source_ref(item: dict[str, Any]) -> SourceRef:
    # The references endpoint wraps each paper in a "citedPaper" object, with contexts and
    # intents at the top level.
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


class SemanticScholarClient(BaseSourceClient):
    """``SourceClient`` for the S2 Graph API. Supports DOI, arXiv, S2, PMID and PMCID ids."""

    def __init__(
        self,
        http: SourceHttpClient,
        *,
        base_url: str = BASE_URL,
        api_key: SecretStr | None = None,
    ) -> None:
        super().__init__(http, name=SourceName.S2)
        self._base_url = base_url.rstrip("/")
        # The key is only ever sent as a header; never in a URL (design §13.1).
        self._headers = {"x-api-key": api_key.get_secret_value()} if api_key else None

    def supports(self, identifier: Identifier) -> bool:
        return identifier.kind in ID_PREFIX

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None:
        self._check_supported(identifier)
        response = await self._http.request(
            "GET",
            f"{self._base_url}/paper/{_paper_id(identifier)}",
            params={"fields": PAPER_FIELDS},
            headers=self._headers,
        )
        if response.status_code == 404:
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
        return _to_source_paper(response.json())

    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        for identifier in identifiers:
            self._check_supported(identifier)
        results: list[SourcePaper | None] = []
        for start in range(0, len(identifiers), BATCH_MAX_IDS):
            chunk = identifiers[start : start + BATCH_MAX_IDS]
            response = await self._http.request(
                "POST",
                f"{self._base_url}/paper/batch",
                params={"fields": PAPER_FIELDS},
                json_body={"ids": [_paper_id(i) for i in chunk]},
                headers=self._headers,
            )
            if not 200 <= response.status_code < 300:
                raise SourceError(
                    SourceName.S2, f"POST /paper/batch -> HTTP {response.status_code}"
                )
            batch = response.json()
            if not isinstance(batch, list) or len(batch) != len(chunk):
                raise SourceError(SourceName.S2, "POST /paper/batch: malformed response")
            for item in batch:
                results.append(None if item is None else _to_source_paper(item))
        return results

    async def get_references(self, identifier: Identifier) -> list[SourceRef] | None:
        self._check_supported(identifier)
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
                return None
            if not 200 <= response.status_code < 300:
                paper = scrub_url(_paper_id(identifier))
                raise SourceError(
                    SourceName.S2,
                    f"HTTP {response.status_code} for references of {paper}",
                )
            data = response.json()
            batch = data.get("data") if isinstance(data, dict) else None
            if not isinstance(batch, list):
                raise SourceError(SourceName.S2, "references: malformed response")
            references.extend(_to_source_ref(item) for item in batch if isinstance(item, dict))
            if len(batch) < REFERENCES_PAGE_SIZE:
                return references
            offset += len(batch)
