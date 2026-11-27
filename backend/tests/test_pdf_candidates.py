"""Tests for ``SourcePdfCandidateProvider`` (design §6.3 order, §17 Q6 identifier-first order; B1).

B1: candidates are built from the paper's identifiers without API calls (arXiv PDF, bioRxiv/
medRxiv v1 PDF, Europe PMC render URL), S2's ``openAccessPdf`` comes from the per-identifier
cache (no ``GET /paper/{id}``), and Unpaywall is queried only when no other candidate exists.
"""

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


class StubCache:
    """Stands in for the S2 client's per-identifier cache (``cached_paper``, no HTTP)."""

    def __init__(self, paper: SourcePaper | None = None) -> None:
        self.paper = paper
        self.calls: list[ExternalIds] = []

    async def cached_paper(self, ids: ExternalIds) -> SourcePaper | None:
        self.calls.append(ids)
        return self.paper


class StubLookup:
    """Stands in for the Unpaywall client."""

    def __init__(self, paper: SourcePaper | None = None, exc: Exception | None = None) -> None:
        self.paper = paper
        self.exc = exc
        self.calls: list[Identifier] = []

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None:
        self.calls.append(identifier)
        if self.exc is not None:
            raise self.exc
        return self.paper


def paper(doi: str, pdf_url: str, source: SourceName) -> SourcePaper:
    return SourcePaper(
        source=source,
        ids=ExternalIds(doi=doi),
        title="t",
        pdf_candidates=[PdfCandidate(url=pdf_url, source=source)],
    )


async def test_order_follows_identifiers_then_cached_s2_then_unpaywall() -> None:
    s2_cache = StubCache(paper("10.1/x", "https://s2.example/paper.pdf", SourceName.S2))
    unpaywall = StubLookup(paper("10.1/x", "https://unpaywall.example/p.pdf", SourceName.UNPAYWALL))
    provider = SourcePdfCandidateProvider(s2=s2_cache, unpaywall=unpaywall)
    ids = ExternalIds(doi="10.1101/2020.04.28.066217", arxiv_id="1706.03762", pmcid="PMC7102627")
    candidates = await provider.pdf_candidates(ids)
    assert [c.source for c in candidates] == [
        SourceName.ARXIV,  # arXiv id -> arXiv PDF URL, no API call (§17 Q6)
        SourceName.BIORXIV,  # 10.1101 DOI -> bioRxiv v1 PDF URL, no API call (§6.3)
        SourceName.BIORXIV,  # ... and medRxiv (the DOI does not say which server)
        SourceName.PUBMED,  # PMCID -> Europe PMC render URL, no API call (§6.3)
        SourceName.S2,  # S2 openAccessPdf from the cache (§6.3)
    ]
    assert candidates[0].url == "https://arxiv.org/pdf/1706.03762"
    assert candidates[1].url == "https://www.biorxiv.org/content/10.1101/2020.04.28.066217v1.pdf"
    assert candidates[2].url == "https://www.medrxiv.org/content/10.1101/2020.04.28.066217v1.pdf"
    assert candidates[3].url == "https://www.ebi.ac.uk/europepmc/articles/PMC7102627?pdf=render"
    assert candidates[4].url == "https://s2.example/paper.pdf"
    # S2 was read from the cache only — the provider never calls get_paper on it.
    assert len(s2_cache.calls) == 1
    # Unpaywall was not queried: other candidates exist.
    assert unpaywall.calls == []


async def test_unpaywall_only_when_no_other_candidate_exists() -> None:
    unpaywall = StubLookup(paper("10.1/x", "https://uw.example/p.pdf", SourceName.UNPAYWALL))
    provider = SourcePdfCandidateProvider(s2=StubCache(), unpaywall=unpaywall)
    candidates = await provider.pdf_candidates(ExternalIds(doi="10.1/x"))
    assert [c.source for c in candidates] == [SourceName.UNPAYWALL]
    assert unpaywall.calls == [Identifier(kind=IdKind.DOI, value="10.1/x")]


async def test_unpaywall_skipped_when_s2_cache_has_a_candidate() -> None:
    s2_cache = StubCache(paper("10.1/x", "https://s2.example/p.pdf", SourceName.S2))
    unpaywall = StubLookup(paper("10.1/x", "https://uw.example/p.pdf", SourceName.UNPAYWALL))
    provider = SourcePdfCandidateProvider(s2=s2_cache, unpaywall=unpaywall)
    candidates = await provider.pdf_candidates(ExternalIds(doi="10.1/x"))
    assert [c.url for c in candidates] == ["https://s2.example/p.pdf"]
    assert unpaywall.calls == []


async def test_dedup_by_url_keeps_first() -> None:
    s2_cache = StubCache(paper("10.1/x", "https://arxiv.org/pdf/1706.03762", SourceName.S2))
    provider = SourcePdfCandidateProvider(s2=s2_cache)
    candidates = await provider.pdf_candidates(ExternalIds(doi="10.1/x", arxiv_id="1706.03762"))
    assert [c.url for c in candidates] == ["https://arxiv.org/pdf/1706.03762"]


async def test_only_applicable_sources_are_consulted() -> None:
    s2_cache = StubCache(paper("10.1/x", "https://s2.example/p.pdf", SourceName.S2))
    unpaywall = StubLookup(paper("10.1/x", "https://uw.example/p.pdf", SourceName.UNPAYWALL))
    provider = SourcePdfCandidateProvider(s2=s2_cache, unpaywall=unpaywall)
    candidates = await provider.pdf_candidates(ExternalIds(doi="10.1/x"))
    # No arXiv/bioRxiv/PMC id: only the cache and (skipped, candidate exists) Unpaywall apply.
    assert [c.source for c in candidates] == [SourceName.S2]
    assert s2_cache.calls == [ExternalIds(doi="10.1/x")]
    assert unpaywall.calls == []


async def test_unpaywall_unavailable_and_no_other_candidate_reraises() -> None:
    provider = SourcePdfCandidateProvider(
        s2=StubCache(),
        unpaywall=StubLookup(exc=SourceUnavailable(SourceName.UNPAYWALL, 600)),
    )
    with pytest.raises(SourceUnavailable):
        await provider.pdf_candidates(ExternalIds(doi="10.1/x"))


async def test_unpaywall_error_is_skipped_when_a_candidate_exists() -> None:
    s2_cache = StubCache(paper("10.1/x", "https://s2.example/p.pdf", SourceName.S2))
    provider = SourcePdfCandidateProvider(
        s2=s2_cache,
        unpaywall=StubLookup(exc=SourceError(SourceName.UNPAYWALL, "boom")),
    )
    candidates = await provider.pdf_candidates(ExternalIds(doi="10.1/x"))
    assert [c.url for c in candidates] == ["https://s2.example/p.pdf"]


async def test_no_identifiers_no_candidates_no_error() -> None:
    provider = SourcePdfCandidateProvider(s2=StubCache(), unpaywall=StubLookup())
    assert await provider.pdf_candidates(ExternalIds()) == []


async def test_s2_cache_miss_without_doi_returns_no_candidates() -> None:
    # No id-derived candidate, no cached S2 record, no DOI -> nothing to try, no error.
    provider = SourcePdfCandidateProvider(s2=StubCache(), unpaywall=StubLookup())
    assert await provider.pdf_candidates(ExternalIds(s2_id=f"{1:040x}")) == []


# --- B1 review: the Unpaywall second pass ------------------------------------------------


async def test_unpaywall_candidates_returns_them_regardless_of_other_candidates() -> None:
    unpaywall = StubLookup(paper("10.1/x", "https://uw.example/p.pdf", SourceName.UNPAYWALL))
    s2_cache = StubCache(paper("10.1/x", "https://s2.example/p.pdf", SourceName.S2))
    provider = SourcePdfCandidateProvider(s2=s2_cache, unpaywall=unpaywall)
    # Even though an S2 candidate exists, the second pass returns Unpaywall's candidates.
    ids = ExternalIds(doi="10.1/x", arxiv_id="1706.03762")
    candidates = await provider.unpaywall_candidates(ids)
    assert [c.url for c in candidates] == ["https://uw.example/p.pdf"]
    assert unpaywall.calls == [Identifier(kind=IdKind.DOI, value="10.1/x")]


async def test_unpaywall_candidates_empty_without_doi_or_lookup() -> None:
    provider = SourcePdfCandidateProvider(s2=StubCache(), unpaywall=StubLookup())
    assert await provider.unpaywall_candidates(ExternalIds(arxiv_id="1706.03762")) == []
    assert await provider.unpaywall_candidates(ExternalIds()) == []
    provider_no_uw = SourcePdfCandidateProvider(s2=StubCache())
    assert await provider_no_uw.unpaywall_candidates(ExternalIds(doi="10.1/x")) == []


async def test_unpaywall_candidates_propagates_source_unavailable() -> None:
    provider = SourcePdfCandidateProvider(
        s2=StubCache(),
        unpaywall=StubLookup(exc=SourceUnavailable(SourceName.UNPAYWALL, 600)),
    )
    with pytest.raises(SourceUnavailable):
        await provider.unpaywall_candidates(ExternalIds(doi="10.1/x"))
