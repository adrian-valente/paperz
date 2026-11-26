"""Shared plumbing for the ``SourceClient`` implementations (design §6.1-§6.3)."""

from typing import Any

from lxml import etree

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, SourceError, SourcePaper, SourceRef
from paperz.core.http import SourceHttpClient, scrub_url


def element_text(node: etree._Element) -> str:
    """All text content of an XML node as one string (``itertext`` yields ``str | bytes``)."""
    return "".join(t.decode() if isinstance(t, bytes) else t for t in node.itertext())


class BaseSourceClient:
    """Common behaviour: a ``SourceHttpClient`` plus the ``SourceClient`` protocol boilerplate.

    ``get_papers`` defaults to looping ``get_paper``; sources with a real batch endpoint (S2)
    override it. ``get_references`` defaults to ``None`` ("this source does not report
    references").
    """

    name: SourceName

    def __init__(self, http: SourceHttpClient, *, name: SourceName) -> None:
        self.name = name
        self._http = http

    def supports(self, identifier: Identifier) -> bool:
        raise NotImplementedError

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None:
        raise NotImplementedError

    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        return [await self.get_paper(identifier) for identifier in identifiers]

    async def get_references(self, identifier: Identifier) -> list[SourceRef] | None:
        return None

    def _check_supported(self, identifier: Identifier) -> None:
        if not self.supports(identifier):
            raise SourceError(
                self.name, f"unsupported identifier {identifier.kind}:{identifier.value}"
            )

    async def _get_json(self, url: str, *, params: dict[str, str] | None = None) -> dict[str, Any]:
        """GET ``url`` and return the parsed body; ``{}`` on 404."""
        response = await self._http.request("GET", url, params=params)
        if response.status_code == 404:
            return {}
        if not 200 <= response.status_code < 300:
            raise SourceError(
                self.name,
                f"GET {scrub_url(url)} -> HTTP {response.status_code}: {response.text[:200]}",
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise SourceError(self.name, f"GET {scrub_url(url)}: invalid JSON ({exc})") from exc
        if not isinstance(data, dict):
            raise SourceError(self.name, f"GET {scrub_url(url)}: expected a JSON object")
        return data
