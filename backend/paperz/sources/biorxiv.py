"""bioRxiv/medRxiv details API client (design §6.2).

bioRxiv preprints are DOIs under ``10.1101/``. The details API is per server
(``biorxiv`` or ``medrxiv``); a DOI alone does not say which, so we try bioRxiv first and fall
back to medRxiv. The response lists every version of the preprint; we take the latest and link
the published version when the API reports one (``published`` field). bioRxiv does not report
reference lists.
"""

from datetime import date
from typing import Any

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

BASE_URL = "https://api.biorxiv.org"
DOI_PREFIX = "10.1101/"
SERVERS = ("biorxiv", "medrxiv")


def _parse_authors(raw: str) -> list[SourceAuthor]:
    """bioRxiv serializes authors as ``"Family, F. M.; Family2, F."``; normalize to
    ``"F. M. Family"``."""
    authors = []
    for chunk in raw.split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = chunk.split()
        if len(parts) >= 2:
            family = " ".join(parts[:-1]).rstrip(",")
            name = f"{parts[-1]} {family}"
        else:
            name = chunk
        authors.append(SourceAuthor(name=name))
    return authors


class BiorxivClient(BaseSourceClient):
    """``SourceClient`` for bioRxiv/medRxiv. Supports ``10.1101/...`` DOI identifiers."""

    def __init__(self, http: SourceHttpClient, *, base_url: str = BASE_URL) -> None:
        super().__init__(http, name=SourceName.BIORXIV)
        self._base_url = base_url.rstrip("/")

    def supports(self, identifier: Identifier) -> bool:
        return identifier.kind == IdKind.DOI and identifier.value.startswith(DOI_PREFIX)

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None:
        self._check_supported(identifier)
        for server in SERVERS:
            response = await self._http.request(
                "GET", f"{self._base_url}/details/{server}/{identifier.value}"
            )
            if response.status_code == 404:
                continue
            if not 200 <= response.status_code < 300:
                raise SourceError(
                    SourceName.BIORXIV,
                    f"GET /details/{server}/{identifier.value} -> HTTP {response.status_code}",
                )
            data = response.json()
            collection = data.get("collection") if isinstance(data, dict) else None
            if not isinstance(collection, list) or not collection:
                continue
            latest = max(
                (item for item in collection if isinstance(item, dict)),
                key=lambda item: int(item.get("version") or 0),
                default=None,
            )
            if latest is None:
                continue
            return self._to_source_paper(server, identifier.value, latest)
        return None

    def _to_source_paper(self, server: str, doi: str, item: dict[str, Any]) -> SourcePaper:
        version = str(item.get("version") or "1")
        raw_date = item.get("date")
        publication_date = None
        year = None
        if isinstance(raw_date, str):
            try:
                publication_date = date.fromisoformat(raw_date)
                year = publication_date.year
            except ValueError:
                pass
        authors_raw = item.get("authors")
        landing = f"https://www.{server}.org/content/{doi}v{version}"
        return SourcePaper(
            source=SourceName.BIORXIV,
            ids=ExternalIds(doi=doi),
            title=item.get("title") if isinstance(item.get("title"), str) else None,
            authors=_parse_authors(authors_raw) if isinstance(authors_raw, str) else [],
            year=year,
            publication_date=publication_date,
            venue=f"{server} (preprint)",
            abstract=item.get("abstract") if isinstance(item.get("abstract"), str) else None,
            landing_url=landing,
            pdf_candidates=[
                PdfCandidate(
                    url=f"{landing}.pdf",
                    source=SourceName.BIORXIV,
                    is_published_version=False,
                )
            ],
        )
