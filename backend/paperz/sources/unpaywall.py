"""Unpaywall client (design §6.3, §13.2).

Unpaywall is used as the open-access PDF locator: ``GET /v2/{doi}?email=...`` returns the
``best_oa_location`` and all ``oa_locations``. The ``email`` parameter is **required** by the
API, so a client without a contact email refuses to call out (permanent ``SourceError``) rather
than sending a keyless request. The email only ever appears in the query string, which
``paperz.core.http`` scrubs from cache keys, fixtures and logs (design §13.1).

Unpaywall also carries basic bibliographic metadata (title, journal, date, authors), which we
return in the ``SourcePaper``.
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

BASE_URL = "https://api.unpaywall.org/v2"


def _location_candidate(location: dict[str, Any], *, best: bool) -> PdfCandidate | None:
    url = location.get("url_for_pdf") or location.get("url")
    if not isinstance(url, str) or not url:
        return None
    license_ = location.get("license")
    version = location.get("version")
    return PdfCandidate(
        url=url,
        source=SourceName.UNPAYWALL,
        license=license_ if isinstance(license_, str) else None,
        is_published_version=(version == "publishedVersion") if isinstance(version, str) else None,
    )


class UnpaywallClient(BaseSourceClient):
    """``SourceClient`` for Unpaywall. Supports DOI identifiers; needs a contact email."""

    def __init__(
        self,
        http: SourceHttpClient,
        *,
        base_url: str = BASE_URL,
        email: str | None = None,
    ) -> None:
        super().__init__(http, name=SourceName.UNPAYWALL)
        self._base_url = base_url.rstrip("/")
        self._email = email

    def supports(self, identifier: Identifier) -> bool:
        return identifier.kind == IdKind.DOI

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None:
        self._check_supported(identifier)
        if not self._email:
            raise SourceError(
                SourceName.UNPAYWALL,
                "PAPERZ_CONTACT_EMAIL is required by the Unpaywall API (design §13.2)",
            )
        response = await self._http.request(
            "GET",
            f"{self._base_url}/{identifier.value}",
            params={"email": self._email},
        )
        if response.status_code == 404:
            return None
        if not 200 <= response.status_code < 300:
            raise SourceError(
                SourceName.UNPAYWALL,
                f"GET /v2/{identifier.value} -> HTTP {response.status_code}",
            )
        data = response.json()
        if not isinstance(data, dict):
            raise SourceError(SourceName.UNPAYWALL, "expected a JSON object")
        doi = data.get("doi")
        title = data.get("title")
        journal = data.get("journal_name")
        raw_date = data.get("published_date")
        publication_date = None
        year = None
        if isinstance(raw_date, str):
            try:
                publication_date = date.fromisoformat(raw_date)
                year = publication_date.year
            except ValueError:
                pass
        authors = []
        for z_author in data.get("z_authors") or []:
            if not isinstance(z_author, dict):
                continue
            # The live v2 API sends `raw_author_name`; the older documented format (still seen
            # on some records) splits it into `given`/`family`.
            raw_name = z_author.get("raw_author_name")
            if isinstance(raw_name, str) and raw_name.strip():
                name = raw_name.strip()
            else:
                given = z_author.get("given") or ""
                family = z_author.get("family") or ""
                name = " ".join(part for part in (given, family) if part)
            if name:
                authors.append(SourceAuthor(name=name))
        candidates: list[PdfCandidate] = []
        best = data.get("best_oa_location")
        if isinstance(best, dict):
            candidate = _location_candidate(best, best=True)
            if candidate:
                candidates.append(candidate)
        seen = {c.url for c in candidates}
        for location in data.get("oa_locations") or []:
            if not isinstance(location, dict):
                continue
            candidate = _location_candidate(location, best=False)
            if candidate and candidate.url not in seen:
                seen.add(candidate.url)
                candidates.append(candidate)
        return SourcePaper(
            source=SourceName.UNPAYWALL,
            ids=ExternalIds(doi=doi.lower() if isinstance(doi, str) else identifier.value),
            title=title if isinstance(title, str) else None,
            authors=authors,
            year=year,
            publication_date=publication_date,
            venue=journal if isinstance(journal, str) else None,
            landing_url=data.get("doi_url") if isinstance(data.get("doi_url"), str) else None,
            pdf_candidates=candidates,
        )
