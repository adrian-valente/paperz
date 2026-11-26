"""Tests for ``SourcePdfCandidateProvider`` (design §6.3 order, §17 Q6 identifier-first order)."""

import pytest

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
from paperz.sources.pdf_candidates import SourcePdfCandidateProvider


class StubLookup:
    """Stands in for the S2 / bioRxiv / Unpaywall clients."""

    def __init__(self, paper: SourcePaper | None = None, exc: Exception | None = None) -> None:
        self.paper = paper
        self.exc = exc
        self.calls: list[Identifier] = []

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None:
        self.calls.append(identifier)
        if self.exc is not None:
            raise self.exc
        return self.paper


class StubPmc:
    def __init__(self, candidate: PdfCandidate | None = None, exc: Exception | None = None) -> None:
        self.candidate = candidate
        self.exc = exc
        self.calls: list[str] = []

    async def pmc_oa_pdf(self, pmcid: str) -> PdfCandidate | None:
        self.calls.append(pmcid)
        if self.exc is not None:
            raise self.exc
        return self.candidate


def paper(doi: str, pdf_url: str, source: SourceName) -> SourcePaper:
    return SourcePaper(
        source=source,
        ids=ExternalIds(doi=doi),
        title="t",
        pdf_candidates=[PdfCandidate(url=pdf_url, source=source)],
    )


async def test_order_follows_identifiers_then_design_63() -> None:
    provider = SourcePdfCandidateProvider(
        s2=StubLookup(paper("10.1/x", "https://s2.example/paper.pdf", SourceName.S2)),
        biorxiv=StubLookup(
            paper("10.1101/2020.04.28.066217", "https://biorxiv.example/p.pdf", SourceName.BIORXIV)
        ),
        pubmed=StubPmc(PdfCandidate(url="https://pmc.example/p.pdf", source=SourceName.PUBMED)),
        unpaywall=StubLookup(
            paper("10.1/x", "https://unpaywall.example/p.pdf", SourceName.UNPAYWALL)
        ),
    )
    ids = ExternalIds(doi="10.1101/2020.04.28.066217", arxiv_id="1706.03762", pmcid="PMC7102627")
    candidates = await provider.pdf_candidates(ids)
    assert [c.source for c in candidates] == [
        SourceName.ARXIV,  # arXiv id -> arXiv PDF first (§17 Q6)
        SourceName.BIORXIV,  # 10.1101 DOI -> bioRxiv (§6.3)
        SourceName.PUBMED,  # PMCID -> PMC OA (§6.3)
        SourceName.S2,  # S2 openAccessPdf (§6.3)
        SourceName.UNPAYWALL,  # Unpaywall best_oa_location (§6.3)
    ]
    assert candidates[0].url == "https://arxiv.org/pdf/1706.03762"


async def test_dedup_by_url_keeps_first() -> None:
    provider = SourcePdfCandidateProvider(
        s2=StubLookup(paper("10.1/x", "https://arxiv.org/pdf/1706.03762", SourceName.S2)),
        unpaywall=StubLookup(
            paper("10.1/x", "https://arxiv.org/pdf/1706.03762", SourceName.UNPAYWALL)
        ),
    )
    candidates = await provider.pdf_candidates(ExternalIds(doi="10.1/x", arxiv_id="1706.03762"))
    assert [c.url for c in candidates] == ["https://arxiv.org/pdf/1706.03762"]


async def test_only_applicable_sources_are_called() -> None:
    s2 = StubLookup(paper("10.1/x", "https://s2.example/p.pdf", SourceName.S2))
    biorxiv = StubLookup()
    pubmed = StubPmc()
    unpaywall = StubLookup(paper("10.1/x", "https://uw.example/p.pdf", SourceName.UNPAYWALL))
    provider = SourcePdfCandidateProvider(
        s2=s2, biorxiv=biorxiv, pubmed=pubmed, unpaywall=unpaywall
    )
    candidates = await provider.pdf_candidates(ExternalIds(doi="10.1/x"))
    assert biorxiv.calls == []  # not a 10.1101 DOI
    assert pubmed.calls == []  # no PMCID
    assert [c.source for c in candidates] == [SourceName.S2, SourceName.UNPAYWALL]
    assert s2.calls == [Identifier(kind=IdKind.DOI, value="10.1/x")]


async def test_permanent_source_error_is_skipped_but_others_still_used() -> None:
    provider = SourcePdfCandidateProvider(
        s2=StubLookup(exc=SourceError(SourceName.S2, "boom")),
        unpaywall=StubLookup(paper("10.1/x", "https://uw.example/p.pdf", SourceName.UNPAYWALL)),
    )
    candidates = await provider.pdf_candidates(ExternalIds(doi="10.1/x"))
    assert [c.url for c in candidates] == ["https://uw.example/p.pdf"]


async def test_all_unavailable_reraises_so_pipeline_defers() -> None:
    provider = SourcePdfCandidateProvider(
        s2=StubLookup(exc=SourceUnavailable(SourceName.S2, 600)),
        unpaywall=StubLookup(exc=SourceUnavailable(SourceName.UNPAYWALL, 600)),
    )
    with pytest.raises(SourceUnavailable):
        await provider.pdf_candidates(ExternalIds(doi="10.1/x"))


async def test_some_unavailable_but_a_candidate_found_does_not_raise() -> None:
    provider = SourcePdfCandidateProvider(
        s2=StubLookup(exc=SourceUnavailable(SourceName.S2, 600)),
        unpaywall=StubLookup(paper("10.1/x", "https://uw.example/p.pdf", SourceName.UNPAYWALL)),
    )
    candidates = await provider.pdf_candidates(ExternalIds(doi="10.1/x"))
    assert [c.url for c in candidates] == ["https://uw.example/p.pdf"]


async def test_no_identifiers_no_candidates_no_error() -> None:
    provider = SourcePdfCandidateProvider(s2=StubLookup())
    assert await provider.pdf_candidates(ExternalIds()) == []
