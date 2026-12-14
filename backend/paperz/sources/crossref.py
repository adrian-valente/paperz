"""Crossref REST API client (design §6.2, §13.2).

Works by DOI only, plus a bibliographic **search** (:meth:`CrossrefClient.search_bibliographic`,
``GET /works?query.bibliographic=...``) used as the fallback when a publisher landing page blocks
automated access: the title words of the pasted URL's slug are searched and a confident
match's DOI continues normal resolution. Also an **alternative-id lookup**
(:meth:`CrossrefClient.lookup_by_alternative_id`, ``GET /works?filter=alternative-id:...``) used
to resolve Elsevier PII URLs without fetching the page: PIIs are registered as
``alternative-id`` values, so ``filter=alternative-id:<PII>`` finds the work directly. When a
contact email is configured it is sent as the ``mailto`` query parameter, which puts us in
Crossref's polite pool. The email is scrubbed from cache keys and logs by ``paperz.core.http``.
Crossref also supplies reference lists (``reference`` array of a work) and publisher PDF links
(``link`` entries with a PDF content type).
"""

from datetime import date
from typing import Any
from urllib.parse import quote

from lxml import etree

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
from paperz.core.http import SourceHttpClient
from paperz.references.citation_match import CitationCandidate, first_page_of, normalize_surname
from paperz.sources.base import BaseSourceClient, element_text

BASE_URL = "https://api.crossref.org"

#: Default number of works a bibliographic search returns.
SEARCH_ROWS_DEFAULT = 5

#: Default number of works an alternative-id (PII) lookup returns: 2, so an ambiguous answer
#: (more than one matching work) is detectable and can be rejected by the caller.
ALTERNATIVE_ID_ROWS_DEFAULT = 2

#: Number of candidates the citation-key search asks for (R3): the matcher walks them in rank
#: order and accepts the first that passes the acceptance rule.
CITATION_CANDIDATES_ROWS = 3


def _strip_jats(abstract: str) -> str:
    """Crossref abstracts are JATS XML fragments; extract the text content."""
    try:
        root = etree.fromstring(
            f'<abstract xmlns:jats="http://www.ncbi.nlm.nih.gov/JATS1">{abstract}</abstract>'.encode()
        )
    except etree.XMLSyntaxError:
        return abstract
    return " ".join(element_text(root).split())


def _author_name(author: dict[str, Any]) -> str:
    given = author.get("given") or ""
    family = author.get("family") or ""
    return " ".join(part for part in (given, family) if part)


def _year_of(parts: dict[str, Any] | None) -> int | None:
    if not isinstance(parts, dict):
        return None
    date_parts = parts.get("date-parts")
    if isinstance(date_parts, list) and date_parts and isinstance(date_parts[0], list):
        year = date_parts[0][0]
        if isinstance(year, int):
            return year
    return None


def _date_of(message: dict[str, Any]) -> date | None:
    for key in ("published-print", "published-online", "issued", "created"):
        year = _year_of(message.get(key))
        if year is not None:
            parts = message[key]["date-parts"][0]
            month = parts[1] if len(parts) > 1 and isinstance(parts[1], int) else 1
            day = parts[2] if len(parts) > 2 and isinstance(parts[2], int) else 1
            try:
                return date(year, month, day)
            except ValueError:
                return date(year, 1, 1)
    return None


def _to_ref(ref: dict[str, Any]) -> SourceRef:
    doi = ref.get("DOI")
    title = ref.get("article-title") or ref.get("unstructured")
    authors = [
        name
        for name in (_author_name(a) for a in ref.get("author") or [] if isinstance(a, dict))
        if name
    ]
    year = _year_of(ref.get("issued") or ref.get("published"))
    return SourceRef(
        ids=ExternalIds(doi=doi.lower() if isinstance(doi, str) else None),
        title=title if isinstance(title, str) else None,
        year=year,
        authors=authors,
        raw=ref.get("unstructured") if isinstance(ref.get("unstructured"), str) else None,
    )


def _item_to_paper(item: dict[str, Any]) -> SourcePaper:
    """Map one ``/works`` list item to a :class:`SourcePaper` (title, authors, year, venue,
    landing URL from ``resource.primary.URL`` with the ``URL`` fallback; the DOI is lowercased).
    Items without a DOI still map — their ``ids`` are simply empty."""
    doi = item.get("DOI")
    titles = item.get("title") or []
    containers = item.get("container-title") or []
    authors: list[SourceAuthor] = []
    for author in item.get("author") or []:
        if not isinstance(author, dict):
            continue
        name = _author_name(author)
        if name:
            authors.append(SourceAuthor(name=name))
    resource = item.get("resource")
    primary = resource.get("primary") if isinstance(resource, dict) else None
    landing = primary.get("URL") if isinstance(primary, dict) else None
    if not isinstance(landing, str) or not landing:
        landing = item.get("URL")
    if not isinstance(landing, str) or not landing:
        landing = f"https://doi.org/{doi.lower()}" if isinstance(doi, str) and doi else None
    return SourcePaper(
        source=SourceName.CROSSREF,
        ids=ExternalIds(doi=doi.lower() if isinstance(doi, str) else None),
        title=titles[0] if titles and isinstance(titles[0], str) else None,
        authors=authors,
        year=_year_of(item.get("issued")),
        venue=containers[0] if containers and isinstance(containers[0], str) else None,
        landing_url=landing,
    )


def _item_to_candidate(item: dict[str, Any]) -> CitationCandidate:
    """Map one ``/works`` list item to a :class:`CitationCandidate` for the citation-key matcher
    (R3): DOI, title, issued year, author surnames in order (normalized), volume, first page of
    the page range, the container titles and short container titles, and Crossref's score (carried
    for reporting only — the acceptance rule never uses it)."""
    doi = item.get("DOI")
    titles = item.get("title") or []
    surnames = tuple(
        normalize_surname(author["family"])
        for author in item.get("author") or []
        if isinstance(author, dict) and isinstance(author.get("family"), str) and author["family"]
    )
    containers = tuple(
        value
        for key in ("container-title", "short-container-title")
        for value in item.get(key) or []
        if isinstance(value, str) and value
    )
    pages = item.get("page")
    score = item.get("score")
    return CitationCandidate(
        source=SourceName.CROSSREF.value,
        doi=doi.lower() if isinstance(doi, str) and doi else None,
        title=titles[0] if titles and isinstance(titles[0], str) else None,
        year=_year_of(item.get("issued")),
        surnames=surnames,
        volume=item.get("volume") if isinstance(item.get("volume"), str) else None,
        first_page=first_page_of(pages) if isinstance(pages, str) else None,
        containers=containers,
        score=float(score) if isinstance(score, (int, float)) else None,
    )


class CrossrefClient(BaseSourceClient):
    """``SourceClient`` for Crossref. Supports DOI identifiers only, plus the bibliographic
    title search :meth:`search_bibliographic` (the blocked-landing-page fallback) and the
    alternative-id lookup :meth:`lookup_by_alternative_id` (Elsevier PII URLs)."""

    def __init__(
        self,
        http: SourceHttpClient,
        *,
        base_url: str = BASE_URL,
        contact_email: str | None = None,
    ) -> None:
        super().__init__(http, name=SourceName.CROSSREF)
        self._base_url = base_url.rstrip("/")
        self._mailto = contact_email

    def supports(self, identifier: Identifier) -> bool:
        return identifier.kind == IdKind.DOI

    def _params(self) -> dict[str, str]:
        # Polite pool: identify ourselves (design §13.2). Scrubbed from cache keys by core.http.
        return {"mailto": self._mailto} if self._mailto else {}

    async def _get_work(self, doi: str) -> dict[str, Any] | None:
        response = await self._http.request(
            "GET", f"{self._base_url}/works/{quote(doi, safe='')}", params=self._params()
        )
        if response.status_code == 404:
            return None
        if not 200 <= response.status_code < 300:
            raise SourceError(
                SourceName.CROSSREF, f"GET /works/{doi} -> HTTP {response.status_code}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise SourceError(
                SourceName.CROSSREF, f"GET /works/{doi}: invalid JSON ({exc})"
            ) from exc
        message = data.get("message") if isinstance(data, dict) else None
        return message if isinstance(message, dict) else None

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None:
        self._check_supported(identifier)
        message = await self._get_work(identifier.value)
        if message is None:
            return None
        doi = message.get("DOI")
        titles = message.get("title") or []
        containers = message.get("container-title") or []
        abstract = message.get("abstract")
        authors = []
        for author in message.get("author") or []:
            if not isinstance(author, dict):
                continue
            name = _author_name(author)
            if not name:
                continue
            orcid = author.get("ORCID")
            authors.append(
                SourceAuthor(
                    name=name,
                    orcid=orcid.lower() if isinstance(orcid, str) else None,
                )
            )
        pdf_candidates = []
        for link in message.get("link") or []:
            if not isinstance(link, dict):
                continue
            url, content_type = link.get("URL"), link.get("content-type")
            if isinstance(url, str) and content_type == "application/pdf":
                license_ = next(
                    (
                        lic.get("URL")
                        for lic in message.get("license") or []
                        if isinstance(lic, dict) and isinstance(lic.get("URL"), str)
                    ),
                    None,
                )
                pdf_candidates.append(
                    PdfCandidate(url=url, source=SourceName.CROSSREF, license=license_)
                )
        references = message.get("reference")
        return SourcePaper(
            source=SourceName.CROSSREF,
            ids=ExternalIds(doi=doi.lower() if isinstance(doi, str) else identifier.value),
            title=titles[0] if titles and isinstance(titles[0], str) else None,
            authors=authors,
            year=_year_of(message.get("issued")),
            publication_date=_date_of(message),
            venue=containers[0] if containers and isinstance(containers[0], str) else None,
            abstract=_strip_jats(abstract) if isinstance(abstract, str) else None,
            landing_url=f"https://doi.org/{identifier.value}",
            pdf_candidates=pdf_candidates,
            references=[_to_ref(r) for r in references if isinstance(r, dict)]
            if isinstance(references, list)
            else None,
            reference_count=message.get("reference-count")
            if isinstance(message.get("reference-count"), int)
            else None,
        )

    async def get_references(self, identifier: Identifier) -> list[SourceRef] | None:
        self._check_supported(identifier)
        message = await self._get_work(identifier.value)
        if message is None:
            return None
        references = message.get("reference")
        if not isinstance(references, list):
            return None
        return [_to_ref(r) for r in references if isinstance(r, dict)]

    async def search_bibliographic(
        self, query: str, *, rows: int = SEARCH_ROWS_DEFAULT
    ) -> list[SourcePaper]:
        """``GET /works?query.bibliographic=<query>&rows=<rows>`` — a bibliographic (title)
        search, most relevant first (design §6.2).

        This is the fallback for landing pages that block automated access: the caller
        passes the title words derived from the pasted URL's slug and matches the results with
        :func:`paperz.pipeline.resolve_url.match_title_candidate`. Goes through the same HTTP
        layer as every other call (rate limit, response cache, polite ``mailto``). Each hit
        carries its DOI and, when Crossref records one, the publisher's landing URL
        (``resource.primary.URL``), which the host-consistency bonus in the matcher uses.
        Only DOI-bearing works are returned — resolution continues with the DOI.
        """
        response = await self._http.request(
            "GET",
            f"{self._base_url}/works",
            params={**self._params(), "query.bibliographic": query, "rows": str(rows)},
        )
        if response.status_code == 404:
            return []
        if not 200 <= response.status_code < 300:
            raise SourceError(
                SourceName.CROSSREF,
                f"GET /works?query.bibliographic -> HTTP {response.status_code}",
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise SourceError(
                SourceName.CROSSREF, f"GET /works?query.bibliographic: invalid JSON ({exc})"
            ) from exc
        message = data.get("message") if isinstance(data, dict) else None
        items = message.get("items") if isinstance(message, dict) else None
        if not isinstance(items, list):
            raise SourceError(SourceName.CROSSREF, "GET /works: malformed response")
        papers: list[SourcePaper] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            doi = item.get("DOI")
            if not isinstance(doi, str) or not doi:
                continue  # only DOI-bearing works can continue resolution
            papers.append(_item_to_paper(item))
        return papers

    async def lookup_by_alternative_id(
        self, alternative_id: str, *, rows: int = ALTERNATIVE_ID_ROWS_DEFAULT
    ) -> list[SourcePaper]:
        """``GET /works?filter=alternative-id=<id>&rows=<rows>`` — look works up by an
        alternative id (Elsevier PIIs are registered as ``alternative-id`` values, so a
        ``cell.com``/``sciencedirect.com`` PII URL resolves without fetching the page).

        Goes through the same HTTP layer as every other call (rate limit, response cache,
        polite ``mailto``). Returns **every** item of the response, mapped with
        :func:`_item_to_paper` — items without a DOI included, so the caller can apply the
        unambiguity rule itself (:func:`paperz.pipeline.resolve_url.resolve_landing_page`
        accepts only an answer of exactly one item that carries a DOI). 404 → ``[]``.
        """
        response = await self._http.request(
            "GET",
            f"{self._base_url}/works",
            params={
                **self._params(),
                "filter": f"alternative-id:{alternative_id}",
                "rows": str(rows),
            },
        )
        if response.status_code == 404:
            return []
        if not 200 <= response.status_code < 300:
            raise SourceError(
                SourceName.CROSSREF,
                f"GET /works?filter=alternative-id -> HTTP {response.status_code}",
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise SourceError(
                SourceName.CROSSREF, f"GET /works?filter=alternative-id: invalid JSON ({exc})"
            ) from exc
        message = data.get("message") if isinstance(data, dict) else None
        items = message.get("items") if isinstance(message, dict) else None
        if not isinstance(items, list):
            raise SourceError(
                SourceName.CROSSREF, "GET /works?filter=alternative-id: malformed response"
            )
        return [_item_to_paper(item) for item in items if isinstance(item, dict)]

    async def citation_candidates(
        self, query: str, *, rows: int = CITATION_CANDIDATES_ROWS
    ) -> list[CitationCandidate]:
        """``GET /works?query.bibliographic=<query>&rows=<rows>`` — **typed citation candidates**
        for the citation-key matcher (R3): each hit as a
        :class:`~paperz.references.citation_match.CitationCandidate` (DOI, title, year, author
        surnames in order, volume, first page, container titles, short container titles, score), in
        Crossref's relevance order. ``query`` is the reference as written, with volume and pages
        (:func:`paperz.references.citation_match.build_bibliographic_query`).

        Goes through the same HTTP layer as every other call (rate limit, response cache, polite
        ``mailto``). Unlike :meth:`search_bibliographic`, items without a DOI are kept too — the
        matcher decides on the citation details, not on the DOI. 404 → ``[]``.
        """
        response = await self._http.request(
            "GET",
            f"{self._base_url}/works",
            params={**self._params(), "query.bibliographic": query, "rows": str(rows)},
        )
        if response.status_code == 404:
            return []
        if not 200 <= response.status_code < 300:
            raise SourceError(
                SourceName.CROSSREF,
                f"GET /works?query.bibliographic -> HTTP {response.status_code}",
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise SourceError(
                SourceName.CROSSREF, f"GET /works?query.bibliographic: invalid JSON ({exc})"
            ) from exc
        message = data.get("message") if isinstance(data, dict) else None
        items = message.get("items") if isinstance(message, dict) else None
        if not isinstance(items, list):
            raise SourceError(SourceName.CROSSREF, "GET /works: malformed response")
        return [_item_to_candidate(item) for item in items if isinstance(item, dict)]
