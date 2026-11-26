"""arXiv Atom API client (design §6.2, §13.2: at most 1 request every 3 s).

The arXiv API returns Atom XML; parsed with lxml. Supports arXiv identifiers only. arXiv does
not report reference lists, so ``get_references`` returns ``None``.
"""

import re
from datetime import date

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
)
from paperz.core.http import SourceHttpClient
from paperz.sources.base import BaseSourceClient

BASE_URL = "https://export.arxiv.org/api/query"

ATOM = "http://www.w3.org/2005/Atom"
ARXIV_NS = "http://arxiv.org/schemas/atom"
NS = {"atom": ATOM, "arxiv": ARXIV_NS}

_WHITESPACE = re.compile(r"\s+")


def _text(entry: etree._Element, path: str) -> str | None:
    node = entry.find(path, NS)
    if node is None or node.text is None:
        return None
    return _WHITESPACE.sub(" ", node.text).strip() or None


def _abs_id(entry: etree._Element) -> str | None:
    """The arXiv id of an entry, without version (``.../abs/2101.00001v2`` -> ``2101.00001``)."""
    raw = _text(entry, "atom:id")
    if raw is None:
        return None
    tail = raw.rsplit("/abs/", 1)[-1]
    return re.sub(r"v\d+$", "", tail)


def _to_source_paper(entry: etree._Element) -> SourcePaper:
    arxiv_id = _abs_id(entry)
    published = _text(entry, "atom:published")
    doi = _text(entry, "arxiv:doi")
    journal_ref = _text(entry, "arxiv:journal_ref")
    landing_url = None
    pdf_url = None
    for link in entry.findall("atom:link", NS):
        href, type_ = link.get("href"), link.get("type")
        if href is None:
            continue
        if type_ == "text/html" and link.get("rel") == "alternate":
            landing_url = href
        elif type_ == "application/pdf":
            pdf_url = href
    if landing_url is None and arxiv_id is not None:
        landing_url = f"https://arxiv.org/abs/{arxiv_id}"
    if pdf_url is None and arxiv_id is not None:
        pdf_url = f"https://arxiv.org/pdf/{arxiv_id}"
    publication_date = None
    year = None
    if published:
        try:
            publication_date = date.fromisoformat(published[:10])
            year = publication_date.year
        except ValueError:
            pass
    authors = [
        SourceAuthor(name=name)
        for name in (_text(a, "atom:name") for a in entry.findall("atom:author", NS))
        if name
    ]
    return SourcePaper(
        source=SourceName.ARXIV,
        ids=ExternalIds(
            arxiv_id=arxiv_id,
            doi=doi.lower() if doi else None,
        ),
        title=_text(entry, "atom:title"),
        authors=authors,
        year=year,
        publication_date=publication_date,
        venue=journal_ref,
        abstract=_text(entry, "atom:summary"),
        landing_url=landing_url,
        pdf_candidates=[PdfCandidate(url=pdf_url, source=SourceName.ARXIV)] if pdf_url else [],
    )


class ArxivClient(BaseSourceClient):
    """``SourceClient`` for the arXiv API. Supports arXiv identifiers only."""

    def __init__(self, http: SourceHttpClient, *, base_url: str = BASE_URL) -> None:
        super().__init__(http, name=SourceName.ARXIV)
        self._base_url = base_url.rstrip("/")

    def supports(self, identifier: Identifier) -> bool:
        return identifier.kind == IdKind.ARXIV

    async def _query(self, id_list: list[str]) -> list[SourcePaper]:
        response = await self._http.request(
            "GET",
            self._base_url,
            params={"id_list": ",".join(id_list), "max_results": str(len(id_list))},
        )
        if not 200 <= response.status_code < 300:
            raise SourceError(
                SourceName.ARXIV, f"GET {self._base_url} -> HTTP {response.status_code}"
            )
        try:
            root = etree.fromstring(response.content)
        except etree.XMLSyntaxError as exc:
            raise SourceError(SourceName.ARXIV, f"invalid Atom response ({exc})") from exc
        return [_to_source_paper(e) for e in root.findall("atom:entry", NS)]

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None:
        self._check_supported(identifier)
        papers = await self._query([identifier.value])
        return papers[0] if papers else None

    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        for identifier in identifiers:
            self._check_supported(identifier)
        by_id = {p.ids.arxiv_id: p for p in await self._query([i.value for i in identifiers])}
        return [by_id.get(i.value) for i in identifiers]
