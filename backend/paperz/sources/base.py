"""Shared plumbing for the ``SourceClient`` implementations (design §6.1-§6.3)."""

from lxml import etree

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, SourceError, SourcePaper, SourceRef
from paperz.core.http import SourceHttpClient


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
