"""DataCite REST API client (design §6.2; added for papers no other catalogue knows).

DataCite registers DOIs for repositories and preprint servers that Semantic Scholar and
Crossref do not index (alphaXiv, for one), so it is the last metadata source asked for a DOI.
Endpoint: ``GET https://api.datacite.org/dois/{doi}`` — JSON:API, the record in
``data.attributes``; 404 means "no such DOI" (``None``). Supports DOI identifiers only.

Mapping to :class:`SourcePaper`: title = the first ``titles[]`` entry without a ``titleType``;
authors = ``creators[]`` (``givenName`` + ``familyName`` preferred, else ``name``; an
organisational creator — ``nameType: "Organizational"`` — stays as written); year =
``publicationYear``; publication date = the ``dates[]`` entry of type ``Issued``, else
``Available``; venue = ``container.title``, else ``publisher`` (a string or ``{"name": ...}``);
abstract = the ``descriptions[]`` entry of type ``Abstract``; landing URL = ``url``;
references = the ``relatedIdentifiers`` with ``relationType: "References"`` that carry a DOI.

DataCite metadata is CC0. Requests go through :class:`SourceHttpClient` like every other source
(rate limit, cache, circuit breaker, usage).
"""

import re
from datetime import date
from typing import Any
from urllib.parse import quote

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    SourceAuthor,
    SourceError,
    SourcePaper,
    SourceRef,
)
from paperz.core.http import SourceHttpClient
from paperz.sources.base import BaseSourceClient

BASE_URL = "https://api.datacite.org"

#: A DataCite date is at least ``YYYY``, possibly ``YYYY-MM`` or a full timestamp; only the date
#: part matters.
_DATE_RE = re.compile(r"^(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?")


def _parse_date(value: Any) -> date | None:
    """Parse a DataCite date string (``2026``, ``2026-11``, ``2026-11-03``, a timestamp) into a
    :class:`date`; ``None`` when it does not start with a date."""
    if not isinstance(value, str):
        return None
    match = _DATE_RE.match(value.strip())
    if match is None:
        return None
    year = int(match.group(1))
    month = int(match.group(2)) if match.group(2) else 1
    day = int(match.group(3)) if match.group(3) else 1
    try:
        return date(year, month, day)
    except ValueError:
        return date(year, 1, 1)


def _creator_name(creator: dict[str, Any]) -> str | None:
    """The display name of one DataCite creator: ``givenName`` + ``familyName`` for a person,
    else ``name`` (an organisational creator stays as written)."""
    name_type = creator.get("nameType")
    if name_type == "Organizational":
        name = creator.get("name")
        return name.strip() if isinstance(name, str) and name.strip() else None
    given = creator.get("givenName")
    family = creator.get("familyName")
    if isinstance(given, str) and isinstance(family, str) and given.strip() and family.strip():
        return f"{given.strip()} {family.strip()}"
    name = creator.get("name")
    return name.strip() if isinstance(name, str) and name.strip() else None


def _attributes_to_paper(attributes: dict[str, Any], doi: str) -> SourcePaper:
    """Map one ``data.attributes`` object to a :class:`SourcePaper` (see the module docstring)."""
    titles = attributes.get("titles")
    title: str | None = None
    if isinstance(titles, list):
        for entry in titles:
            if not isinstance(entry, dict):
                continue
            if entry.get("titleType") is None and isinstance(entry.get("title"), str):
                title = entry["title"].strip() or None
                break
    creators = attributes.get("creators")
    authors: list[SourceAuthor] = []
    if isinstance(creators, list):
        for creator in creators:
            if not isinstance(creator, dict):
                continue
            name = _creator_name(creator)
            if name:
                authors.append(SourceAuthor(name=name))
    publication_year = attributes.get("publicationYear")
    dates = attributes.get("dates")
    publication_date: date | None = None
    if isinstance(dates, list):
        for wanted in ("Issued", "Available"):
            for entry in dates:
                if isinstance(entry, dict) and entry.get("dateType") == wanted:
                    publication_date = _parse_date(entry.get("date"))
                    if publication_date is not None:
                        break
            if publication_date is not None:
                break
    container = attributes.get("container")
    venue: str | None = None
    if isinstance(container, dict) and isinstance(container.get("title"), str):
        venue = container["title"].strip() or None
    if venue is None:
        publisher = attributes.get("publisher")
        if isinstance(publisher, str):
            venue = publisher.strip() or None
        elif isinstance(publisher, dict) and isinstance(publisher.get("name"), str):
            venue = publisher["name"].strip() or None
    abstract: str | None = None
    descriptions = attributes.get("descriptions")
    if isinstance(descriptions, list):
        for entry in descriptions:
            if isinstance(entry, dict) and entry.get("descriptionType") == "Abstract":
                text = entry.get("description")
                if isinstance(text, str) and text.strip():
                    abstract = " ".join(text.split())
                    break
    landing_url = attributes.get("url")
    references = attributes.get("relatedIdentifiers")
    # DataCite always reports the field (possibly an empty list): ``[]`` when absent.
    refs: list[SourceRef] | None = []
    if isinstance(references, list):
        refs = []
        for entry in references:
            if not isinstance(entry, dict):
                continue
            if entry.get("relationType") != "References":
                continue
            identifier = entry.get("relatedIdentifier")
            if entry.get("relatedIdentifierType") != "DOI" or not isinstance(identifier, str):
                continue
            refs.append(SourceRef(ids=ExternalIds(doi=identifier.lower())))
    return SourcePaper(
        source=SourceName.DATACITE,
        ids=ExternalIds(doi=doi),
        title=title,
        authors=authors,
        year=publication_year if isinstance(publication_year, int) else None,
        publication_date=publication_date,
        venue=venue,
        abstract=abstract,
        landing_url=landing_url if isinstance(landing_url, str) else None,
        references=refs,
    )


class DataCiteClient(BaseSourceClient):
    """``SourceClient`` for DataCite. Supports DOI identifiers only; ``GET /dois/{doi}``."""

    def __init__(self, http: SourceHttpClient, *, base_url: str = BASE_URL) -> None:
        super().__init__(http, name=SourceName.DATACITE)
        self._base_url = base_url.rstrip("/")

    def supports(self, identifier: Identifier) -> bool:
        return identifier.kind == IdKind.DOI

    async def _get_attributes(self, doi: str) -> dict[str, Any] | None:
        response = await self._http.request("GET", f"{self._base_url}/dois/{quote(doi, safe='')}")
        if response.status_code == 404:
            return None
        if not 200 <= response.status_code < 300:
            raise SourceError(
                SourceName.DATACITE, f"GET /dois/{doi} -> HTTP {response.status_code}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise SourceError(
                SourceName.DATACITE, f"GET /dois/{doi}: invalid JSON ({exc})"
            ) from exc
        record = data.get("data") if isinstance(data, dict) else None
        attributes = record.get("attributes") if isinstance(record, dict) else None
        if not isinstance(attributes, dict):
            raise SourceError(SourceName.DATACITE, f"GET /dois/{doi}: malformed response")
        return attributes

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None:
        self._check_supported(identifier)
        attributes = await self._get_attributes(identifier.value)
        if attributes is None:
            return None
        return _attributes_to_paper(attributes, identifier.value.lower())

    async def get_references(self, identifier: Identifier) -> list[SourceRef] | None:
        self._check_supported(identifier)
        attributes = await self._get_attributes(identifier.value)
        if attributes is None:
            return None
        paper = _attributes_to_paper(attributes, identifier.value.lower())
        return paper.references
