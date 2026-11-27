"""Open-access PDF candidate provider (design §6.3, §17 Q6).

Order: the identifiers a paper has come first — an arXiv id yields the arXiv PDF URL directly, a
``10.1101/`` DOI yields the bioRxiv/medRxiv PDF URL, a PMCID yields the Europe PMC render URL —
then S2's ``openAccessPdf`` taken from the **per-identifier cache** (no HTTP call: the paper's own
``resolve`` step already cached its S2 record), then Unpaywall ``best_oa_location`` **only when no
other candidate exists**. Duplicates are removed by URL, keeping the first (best) occurrence.

Building candidates from ids needs no API call where the URL is derivable (arXiv, bioRxiv/medRxiv,
Europe PMC render); T5's download validation rejects the ones that are not real PDFs (e.g. a PMC
article outside the OA subset). This keeps the PDF search off the metadata APIs entirely — in
particular it makes no ``GET /paper/{id}`` call to S2 just to read ``openAccessPdf``.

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
BIORXIV_SERVERS = ("biorxiv", "medrxiv")
BIORXIV_PDF_URL = "https://www.{server}.org/content/{doi}v1.pdf"
EUROPEPMC_RENDER_URL = "https://www.ebi.ac.uk/europepmc/articles/{pmcid}?pdf=render"


class S2PaperCache(Protocol):
    """A pure-cache paper lookup (the S2 client): no HTTP, only per-identifier cache entries."""

    async def cached_paper(self, ids: ExternalIds) -> SourcePaper | None: ...


class PaperLookup(Protocol):
    """Anything that can fetch one paper by identifier (the Unpaywall client)."""

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None: ...


class SourcePdfCandidateProvider:
    """``PdfCandidateProvider`` combining id-derived URLs, the cached S2 record and Unpaywall."""

    def __init__(
        self,
        *,
        s2: S2PaperCache | None = None,
        unpaywall: PaperLookup | None = None,
    ) -> None:
        self._s2 = s2
        self._unpaywall = unpaywall

    async def pdf_candidates(self, ids: ExternalIds) -> list[PdfCandidate]:
        candidates: list[PdfCandidate] = []

        if ids.arxiv_id:
            candidates.append(
                PdfCandidate(
                    url=ARXIV_PDF_URL.format(arxiv_id=ids.arxiv_id), source=SourceName.ARXIV
                )
            )

        if ids.doi and ids.doi.startswith(BIORXIV_DOI_PREFIX):
            # The DOI does not say which server; try both (preprints are OA, so v1 always exists).
            for server in BIORXIV_SERVERS:
                candidates.append(
                    PdfCandidate(
                        url=BIORXIV_PDF_URL.format(server=server, doi=ids.doi),
                        source=SourceName.BIORXIV,
                        is_published_version=False,
                    )
                )

        if ids.pmcid:
            # Europe PMC render URL for the PMC article; non-OA articles reject at download time.
            candidates.append(
                PdfCandidate(
                    url=EUROPEPMC_RENDER_URL.format(pmcid=ids.pmcid), source=SourceName.PUBMED
                )
            )

        if self._s2 is not None and not ids.is_empty():
            # S2's openAccessPdf from the per-identifier cache — no HTTP request.
            paper = await self._s2.cached_paper(ids)
            if paper is not None:
                candidates.extend(paper.pdf_candidates)

        if not candidates and ids.doi and self._unpaywall is not None:
            # Unpaywall only when no other candidate exists (design §6.3 order, kept last).
            # SourceUnavailable propagates so the pipeline defers instead of parking as
            # needs_pdf during an outage.
            candidates.extend(await self.unpaywall_candidates(ids))

        deduped: list[PdfCandidate] = []
        seen: set[str] = set()
        for candidate in candidates:
            if candidate.url not in seen:
                seen.add(candidate.url)
                deduped.append(candidate)
        return deduped

    async def unpaywall_candidates(self, ids: ExternalIds) -> list[PdfCandidate]:
        """Unpaywall candidates only, regardless of any other candidate — the **second pass**
        used by ``pdf_search`` when every first-pass candidate failed to download/validate, so an
        OA copy elsewhere is not missed just because an id-derived candidate existed.
        :class:`SourceUnavailable` propagates (the pipeline defers); permanent errors yield ``[]``.
        """
        if not ids.doi or self._unpaywall is None:
            return []
        try:
            paper = await self._unpaywall.get_paper(Identifier(kind=IdKind.DOI, value=ids.doi))
        except SourceUnavailable:
            raise
        except SourceError:
            return []
        if paper is None:
            return []
        return list(paper.pdf_candidates)
