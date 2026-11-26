"""arXiv client tests against the recorded fixtures (tests/fixtures/arxiv)."""

import httpx
import pytest

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, IdKind, SourceError
from paperz.sources.arxiv import ArxivClient
from tests.fixture_support import Harness, key_for, mocked_sources

ATTENTION = Identifier(kind=IdKind.ARXIV, value="1706.03762")
THERMOMETRY = Identifier(kind=IdKind.ARXIV, value="1304.1068")
ARXIV_QUERY = "https://export.arxiv.org/api/query"

EMPTY_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><id>https://arxiv.org/api/x</id>
<title>arXiv Query: id_list=9999.99999</title></feed>"""


async def test_get_paper_parses_atom_entry() -> None:
    h = Harness()
    arxiv = ArxivClient(h.source_http(SourceName.ARXIV))
    with mocked_sources([SourceName.ARXIV]):
        paper = await arxiv.get_paper(ATTENTION)
    assert paper is not None
    assert paper.source == SourceName.ARXIV
    assert paper.ids.arxiv_id == "1706.03762"  # version suffix v7 stripped
    assert paper.title == "Attention Is All You Need"
    assert paper.authors[0].name == "Ashish Vaswani"
    assert len(paper.authors) == 8
    assert paper.year == 2017
    assert paper.publication_date is not None and str(paper.publication_date) == "2017-06-12"
    assert paper.abstract and "dominant sequence transduction" in paper.abstract.lower()
    assert paper.landing_url == "https://arxiv.org/abs/1706.03762v7"
    assert (
        paper.pdf_candidates == [paper.pdf_candidates[0]]
        and paper.pdf_candidates[0].url == "https://arxiv.org/pdf/1706.03762v7"
    )
    assert paper.pdf_candidates[0].source == SourceName.ARXIV
    assert paper.references is None  # arXiv does not report reference lists
    await h.aclose()


async def test_get_second_paper() -> None:
    h = Harness()
    arxiv = ArxivClient(h.source_http(SourceName.ARXIV))
    with mocked_sources([SourceName.ARXIV]):
        paper = await arxiv.get_paper(THERMOMETRY)
    assert paper is not None
    assert paper.ids.arxiv_id == "1304.1068"
    assert paper.title and "thermometry" in paper.title.lower()
    await h.aclose()


async def test_get_papers_single_request() -> None:
    h = Harness()
    arxiv = ArxivClient(h.source_http(SourceName.ARXIV))
    with mocked_sources([SourceName.ARXIV]):
        papers = await arxiv.get_papers([ATTENTION])
    assert len(papers) == 1 and papers[0] is not None and papers[0].ids.arxiv_id == "1706.03762"
    await h.aclose()


async def test_unknown_id_returns_none() -> None:
    h = Harness()
    arxiv = ArxivClient(h.source_http(SourceName.ARXIV))
    url = f"{ARXIV_QUERY}?id_list=9999.99999&max_results=1"
    with mocked_sources([], extra={key_for("GET", url): httpx.Response(200, text=EMPTY_FEED)}):
        assert await arxiv.get_paper(Identifier(kind=IdKind.ARXIV, value="9999.99999")) is None
    await h.aclose()


async def test_only_arxiv_ids_supported() -> None:
    h = Harness()
    arxiv = ArxivClient(h.source_http(SourceName.ARXIV))
    assert arxiv.supports(ATTENTION)
    assert not arxiv.supports(Identifier(kind=IdKind.DOI, value="10.1/x"))
    with pytest.raises(SourceError, match="unsupported identifier"):
        await arxiv.get_paper(Identifier(kind=IdKind.DOI, value="10.1/x"))
    await h.aclose()


async def test_old_style_id_keeps_slash() -> None:
    h = Harness()
    arxiv = ArxivClient(h.source_http(SourceName.ARXIV))
    feed = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
<entry><id>http://arxiv.org/abs/hep-th/9901001v2</id>
<title>Old style</title><published>1999-01-01T00:00:00Z</published>
<author><name>Doe J</name></author><summary>Abstract.</summary></entry></feed>"""
    url = f"{ARXIV_QUERY}?id_list=hep-th/9901001&max_results=1"
    with mocked_sources([], extra={key_for("GET", url): httpx.Response(200, text=feed)}):
        paper = await arxiv.get_paper(Identifier(kind=IdKind.ARXIV, value="hep-th/9901001"))
    assert paper is not None and paper.ids.arxiv_id == "hep-th/9901001"
    assert paper.landing_url == "https://arxiv.org/abs/hep-th/9901001"
    assert paper.pdf_candidates[0].url == "https://arxiv.org/pdf/hep-th/9901001"
    await h.aclose()
