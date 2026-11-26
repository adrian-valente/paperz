"""Open-access PDF candidate provider (design §6.3, §17 Q6).

Order: the identifiers a paper has come first — an arXiv id yields the arXiv PDF directly, a
``10.1101/`` DOI goes to bioRxiv/medRxiv, a PMCID goes to the PMC OA service — then the §6.3
order S2 ``openAccessPdf`` → Unpaywall ``best_oa_location``. Uploaded PDFs are handled by T5
before this provider is consulted. Duplicates are removed by URL, keeping the first (best)
occurrence.

A source that is temporarily unavailable (``SourceUnavailable``, e.g. an open circuit breaker)
does not abort the search: we fall through to the remaining sources, but if *every* applicable
source was unavailable we re-raise, so the pipeline defers instead of parking the paper as
``needs_pdf`` during an outage.
"""

from typing import Protocol

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    PdfCandidate,
    SourceError,
    SourcePaper,
    SourceUnavailable,
)
from paperz.sources.biorxiv import DOI_PREFIX as BIORXIV_DOI_PREFIX

ARXIV_PDF_URL = "https://arxiv.org/pdf/{arxiv_id}"


class PaperLookup(Protocol):
    """Anything that can fetch one paper by identifier (S2, bioRxiv, Unpaywall clients)."""

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None: ...


class PmcOaLookup(Protocol):
    """The PMC OA PDF lookup (the PubMed client)."""

    async def pmc_oa_pdf(self, pmcid: str) -> PdfCandidate | None: ...


class SourcePdfCandidateProvider:
    """``PdfCandidateProvider`` combining arXiv, bioRxiv, PMC OA, S2 and Unpaywall."""

    def __init__(
        self,
        *,
        s2: PaperLookup | None = None,
        biorxiv: PaperLookup | None = None,
        pubmed: PmcOaLookup | None = None,
        unpaywall: PaperLookup | None = None,
    ) -> None:
        self._s2 = s2
        self._biorxiv = biorxiv
        self._pubmed = pubmed
        self._unpaywall = unpaywall

    async def pdf_candidates(self, ids: ExternalIds) -> list[PdfCandidate]:
        candidates: list[PdfCandidate] = []
        unavailable: SourceUnavailable | None = None
        applicable = False

        if ids.arxiv_id:
            applicable = True
            candidates.append(
                PdfCandidate(
                    url=ARXIV_PDF_URL.format(arxiv_id=ids.arxiv_id), source=SourceName.ARXIV
                )
            )

        if ids.doi and ids.doi.startswith(BIORXIV_DOI_PREFIX) and self._biorxiv is not None:
            applicable = True
            try:
                paper = await self._biorxiv.get_paper(Identifier(kind=IdKind.DOI, value=ids.doi))
            except SourceUnavailable as exc:
                unavailable = unavailable or exc
            except SourceError:
                pass
            else:
                if paper is not None:
                    candidates.extend(paper.pdf_candidates)

        if ids.pmcid and self._pubmed is not None:
            applicable = True
            try:
                candidate = await self._pubmed.pmc_oa_pdf(ids.pmcid)
            except SourceUnavailable as exc:
                unavailable = unavailable or exc
            except SourceError:
                pass
            else:
                if candidate is not None:
                    candidates.append(candidate)

        if self._s2 is not None and not ids.is_empty():
            applicable = True
            try:
                paper = await self._s2.get_paper(ids.identifiers()[0])
            except SourceUnavailable as exc:
                unavailable = unavailable or exc
            except SourceError:
                pass
            else:
                if paper is not None:
                    candidates.extend(paper.pdf_candidates)

        if ids.doi and self._unpaywall is not None:
            applicable = True
            try:
                paper = await self._unpaywall.get_paper(Identifier(kind=IdKind.DOI, value=ids.doi))
            except SourceUnavailable as exc:
                unavailable = unavailable or exc
            except SourceError:
                pass
            else:
                if paper is not None:
                    candidates.extend(paper.pdf_candidates)

        if not candidates and applicable and unavailable is not None:
            raise unavailable

        deduped: list[PdfCandidate] = []
        seen: set[str] = set()
        for candidate in candidates:
            if candidate.url not in seen:
                seen.add(candidate.url)
                deduped.append(candidate)
        return deduped
