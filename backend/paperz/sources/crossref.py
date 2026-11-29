"""Crossref REST API client (design §6.2, §13.2).

Works by DOI only, plus a bibliographic **search** (:meth:`CrossrefClient.search_bibliographic`,
``GET /works?query.bibliographic=...``) used as the fallback when a publisher landing page blocks
automated access (F1): the title words of the pasted URL's slug are searched and a confident
match's DOI continues normal resolution. When a contact email is configured it is sent as the
``mailto`` query parameter, which puts us in Crossref's polite pool. The email is scrubbed from
cache keys and logs by ``paperz.core.http``. Crossref also supplies reference lists
(``reference`` array of a work) and publisher PDF links (``link`` entries with a PDF content
type).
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
from paperz.sources.base import BaseSourceClient, element_text

BASE_URL = "https://api.crossref.org"

#: Default number of works a bibliographic search returns.
SEARCH_ROWS_DEFAULT = 5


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


class CrossrefClient(BaseSourceClient):
    """``SourceClient`` for Crossref. Supports DOI identifiers only, plus the bibliographic
    title search :meth:`search_bibliographic` (the blocked-landing-page fallback, F1)."""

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

        This is the fallback for landing pages that block automated access (F1): the caller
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
                landing = f"https://doi.org/{doi.lower()}"
            papers.append(
                SourcePaper(
                    source=SourceName.CROSSREF,
                    ids=ExternalIds(doi=doi.lower()),
                    title=titles[0] if titles and isinstance(titles[0], str) else None,
                    authors=authors,
                    year=_year_of(item.get("issued")),
                    venue=containers[0] if containers and isinstance(containers[0], str) else None,
                    landing_url=landing,
                )
            )
        return papers
