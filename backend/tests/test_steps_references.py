"""Tests for the ``references`` pipeline step (``paperz.pipeline.steps.reference_metadata``).

The step fetches metadata + abstract for a library paper's linked references that are not in
the library and were never attempted (``metadata_fetched_at IS NULL``), through the real source
clients over respx with synthetic responses: the S2 batch (chunked, per-identifier cache), the
PubMed batch for abstracts still missing, and capped Crossref lookups by DOI. References are
never enqueued and never processed; existing values and human edits are never overwritten;
``metadata_fetched_at`` is set on every attempted paper; a throttled/unavailable source defers
(``SourceUnavailable`` propagates) instead of failing. The ``needs_pdf`` park path runs the same
fetch through the ``on_needs_pdf`` hook wired in ``build_steps``.
"""

import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote
from uuid import UUID

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, QueueItemKind, QueueItemState, SourceName
from paperz.contracts.fakes import FakePdfCandidateProvider, InMemoryBlobStore
from paperz.contracts.pipeline import StepContext
from paperz.contracts.sources import SourceClient, SourceUnavailable
from paperz.core.settings import Settings
from paperz.models.papers import Citation, Paper
from paperz.models.queue import QueueItem
from paperz.pipeline.base import Pipeline
from paperz.pipeline.steps import build_steps
from paperz.pipeline.steps.reference_metadata import (
    CROSSREF_MAX_PER_PAPER,
    ReferenceMetadataStep,
    fetch_reference_metadata,
)
from paperz.queue.dispatcher import Dispatcher
from paperz.sources.crossref import CrossrefClient
from paperz.sources.pubmed import PubMedClient
from paperz.sources.semantic_scholar import SemanticScholarClient
from tests.fixture_support import Harness
from tests.test_queue_support import (
    TEST_POLL,
    get_item,
    make_item,
    make_paper,
)
from tests.test_queue_support import db_sm as db_sm  # fixture re-export

pytestmark = pytest.mark.db

S2_BATCH_URL = "https://api.semanticscholar.org/graph/v1/paper/batch"
CROSSREF_WORKS_URL = "https://api.crossref.org/works"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


def _s2_entry(
    paper_id: str,
    doi: str | None,
    *,
    title: str,
    abstract: str | None = None,
    pmid: str | None = None,
    arxiv: str | None = None,
    year: int = 2020,
) -> dict[str, Any]:
    ext: dict[str, Any] = {"CorpusId": abs(hash(paper_id)) % 10**9}
    if doi:
        ext["DOI"] = doi
    if pmid:
        ext["PubMed"] = pmid
    if arxiv:
        ext["ArXiv"] = arxiv
    return {
        "paperId": paper_id,
        "title": title,
        "authors": [{"name": "Ada Lovelace", "authorId": "1"}],
        "year": year,
        "venue": "Journal of Tests",
        "abstract": abstract,
        "externalIds": ext,
        "publicationDate": f"{year}-03-04",
        "url": f"https://www.semanticscholar.org/paper/{paper_id}",
        "referenceCount": 0,
        "references": [],
    }


def _clients(h: Harness, *, batch_size: int = 100) -> dict[SourceName, SourceClient]:
    return {
        SourceName.S2: SemanticScholarClient(
            h.source_http(SourceName.S2), cache=h.cache, batch_size=batch_size
        ),
        SourceName.PUBMED: PubMedClient(h.source_http(SourceName.PUBMED)),
        SourceName.CROSSREF: CrossrefClient(h.source_http(SourceName.CROSSREF)),
    }


async def _ref_paper(session: AsyncSession, **kwargs: object) -> Paper:
    """A reference paper without a title, so the fill-only upsert can fill it."""
    kwargs.pop("title", None)
    paper = Paper(title=None, **kwargs)
    session.add(paper)
    await session.flush()
    return paper


async def _citing_with_refs(
    session: AsyncSession,
    refs: list[Paper],
    *,
    in_library_refs: int = 0,
) -> Paper:
    citing = await make_paper(
        session, "citing library paper", in_library=True, status=PaperStatus.ANALYZING
    )
    for ref in refs:
        session.add(Citation(citing_id=citing.id, cited_id=ref.id, sources=["s2"]))
    await session.flush()
    return citing


async def _ctx(session: AsyncSession, paper_id: UUID) -> StepContext:
    from paperz.contracts.fakes import RecordingEnqueuer, RecordingPublisher

    return StepContext(
        paper_id=paper_id,
        queue_item_id=UUID(int=0),
        kind=QueueItemKind.PROCESS,
        session=session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )


# --------------------------------------------------------------------- the step itself


async def test_step_fetches_metadata_for_out_of_library_references(
    db_session: AsyncSession,
) -> None:
    h = Harness()
    async with db_session as session:
        ref_a = await _ref_paper(session, doi="10.5555/a", status=PaperStatus.UNPROCESSED)
        ref_b = await _ref_paper(session, arxiv_id="2101.00001", status=PaperStatus.UNPROCESSED)
        ref_library = await make_paper(
            session, "already in library", doi="10.5555/lib", in_library=True
        )
        ref_done = await make_paper(
            session,
            "already fetched",
            doi="10.5555/done",
            status=PaperStatus.UNPROCESSED,
            metadata_fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
        citing = await _citing_with_refs(session, [ref_a, ref_b, ref_library, ref_done])

        with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:

            def batch(request: httpx.Request) -> httpx.Response:
                ids = json.loads(request.content)["ids"]
                entries = {
                    "DOI:10.5555/a": _s2_entry(
                        "a" * 40, "10.5555/a", title="Reference A", abstract="Abstract A."
                    ),
                    "arXiv:2101.00001": _s2_entry(
                        "b" * 40,
                        None,
                        title="Reference B",
                        abstract="Abstract B.",
                        arxiv="2101.00001",
                    ),
                }
                return httpx.Response(200, json=[entries.get(i) for i in ids])

            router.post(S2_BATCH_URL).mock(side_effect=batch)
            step = ReferenceMetadataStep(clients=_clients(h))
            result = await step.run(await _ctx(session, citing.id))

        assert result.outcome == "continue"
        await session.flush()
        for ref in (ref_a, ref_b, ref_library, ref_done):
            await session.refresh(ref)
        assert ref_a.title == "Reference A"
        assert ref_a.abstract == "Abstract A."
        assert ref_a.venue == "Journal of Tests"
        assert ref_a.metadata_fetched_at is not None
        assert ref_a.in_library is False
        assert ref_a.status is PaperStatus.UNPROCESSED  # never processed
        assert ref_b.title == "Reference B"
        assert ref_b.metadata_fetched_at is not None
        # in-library and already-fetched references are not attempted again
        assert ref_library.title == "already in library"
        assert ref_library.metadata_fetched_at is None
        assert ref_done.metadata_fetched_at == datetime(2026, 1, 1, tzinfo=UTC)
        assert (ref_a.field_sources or {}).get("title") == SourceName.S2
        # no queue item was created for any reference
        items = (await session.execute(select(QueueItem))).scalars().all()
        assert not ({i.paper_id for i in items} & {ref_a.id, ref_b.id, ref_library.id, ref_done.id})
    await h.aclose()


async def test_step_chunks_the_s2_batch(db_session: AsyncSession) -> None:
    h = Harness()
    async with db_session as session:
        refs = [
            await make_paper(
                session, f"ref {i}", doi=f"10.5555/c{i}", status=PaperStatus.UNPROCESSED
            )
            for i in range(5)
        ]
        citing = await _citing_with_refs(session, refs)
        with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
            calls: list[list[str]] = []

            def batch(request: httpx.Request) -> httpx.Response:
                ids = json.loads(request.content)["ids"]
                calls.append(ids)
                return httpx.Response(200, json=[None] * len(ids))

            router.post(S2_BATCH_URL).mock(side_effect=batch)
            stats = await fetch_reference_metadata(
                session, citing.id, clients=_clients(h, batch_size=2)
            )
        assert len(calls) == 3  # 5 ids in chunks of at most 2
        assert [len(c) for c in calls] == [2, 2, 1]
        assert stats.candidates == 5
        assert stats.failed == 5
        for ref in refs:
            await session.refresh(ref)
            assert ref.metadata_fetched_at is not None  # attempted, nothing found
    await h.aclose()


async def test_s2_per_identifier_cache_serves_repeat_lookups_without_http(
    db_session: AsyncSession,
) -> None:
    h = Harness()
    async with db_session as session:
        ref = await _ref_paper(session, doi="10.5555/cached", status=PaperStatus.UNPROCESSED)
        citing = await _citing_with_refs(session, [ref])
        clients = _clients(h)
        with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
            calls = []

            def batch(request: httpx.Request) -> httpx.Response:
                ids = json.loads(request.content)["ids"]
                calls.append(ids)
                return httpx.Response(
                    200,
                    json=[
                        _s2_entry("c" * 40, "10.5555/cached", title="Cached", abstract="abs")
                        if i == "DOI:10.5555/cached"
                        else None
                        for i in ids
                    ],
                )

            router.post(S2_BATCH_URL).mock(side_effect=batch)
            # warm the per-identifier cache exactly as resolve does
            from paperz.contracts.sources import Identifier, IdKind

            s2_client = clients[SourceName.S2]
            assert s2_client is not None
            await s2_client.get_papers([Identifier(kind=IdKind.DOI, value="10.5555/cached")])
            assert len(calls) == 1
            await fetch_reference_metadata(session, citing.id, clients=clients)
        assert len(calls) == 1  # the step's batch was served from the cache, no second request
        await session.refresh(ref)
        assert ref.title == "Cached"
        assert ref.metadata_fetched_at is not None
    await h.aclose()


async def test_fill_only_missing_and_never_overwrites(db_session: AsyncSession) -> None:
    h = Harness()
    async with db_session as session:
        # a human-set title (source human) must survive the S2 upsert
        ref = await make_paper(
            session,
            "Human title",
            doi="10.5555/human",
            status=PaperStatus.UNPROCESSED,
            field_sources={"title": SourceName.HUMAN},
        )
        citing = await _citing_with_refs(session, [ref])
        with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
            router.post(S2_BATCH_URL).mock(
                return_value=httpx.Response(
                    200,
                    json=[
                        _s2_entry(
                            "h" * 40,
                            "10.5555/human",
                            title="S2 title",
                            abstract="Filled abstract.",
                            year=2021,
                        )
                    ],
                )
            )
            await fetch_reference_metadata(session, citing.id, clients=_clients(h))
        await session.refresh(ref)
        assert ref.title == "Human title"  # never overwritten
        assert ref.abstract == "Filled abstract."  # missing field filled
        assert ref.year == 2021
        sources = ref.field_sources or {}
        assert sources["title"] == SourceName.HUMAN
        assert sources["abstract"] == SourceName.S2
    await h.aclose()


async def test_merge_when_the_s2_response_reveals_a_duplicate(db_session: AsyncSession) -> None:
    h = Harness()
    async with db_session as session:
        # The cited stub carries an S2 id; the S2 record for it also carries a DOI that another
        # row already owns -> the two rows are one paper and get merged (the stub survives, the
        # DOI owner is folded into it).
        stub = await _ref_paper(session, s2_id="d" * 40, status=PaperStatus.UNPROCESSED)
        owner = await make_paper(
            session, "owner", doi="10.5555/dup", status=PaperStatus.READY, in_library=True
        )
        citing = await _citing_with_refs(session, [stub])
        with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
            router.post(S2_BATCH_URL).mock(
                return_value=httpx.Response(
                    200,
                    json=[
                        _s2_entry("d" * 40, "10.5555/dup", title="The real paper", abstract="abs")
                    ],
                )
            )
            stats = await fetch_reference_metadata(session, citing.id, clients=_clients(h))
        await session.flush()
        assert stats.merged == 1
        edges = (
            (await session.execute(select(Citation).where(Citation.citing_id == citing.id)))
            .scalars()
            .all()
        )
        assert len(edges) == 1
        assert edges[0].cited_id == owner.id  # the surviving (DOI-owning) row keeps the edge
        await session.refresh(owner)
        assert owner.abstract == "abs"
        assert stub.id not in {p.id for p in (await session.execute(select(Paper))).scalars().all()}
    await h.aclose()


async def test_crossref_lookups_are_capped_per_citing_paper(db_session: AsyncSession) -> None:
    h = Harness()
    async with db_session as session:
        refs = [
            await make_paper(
                session, f"doi ref {i}", doi=f"10.5555/x{i}", status=PaperStatus.UNPROCESSED
            )
            for i in range(CROSSREF_MAX_PER_PAPER + 5)
        ]
        citing = await _citing_with_refs(session, refs)
        with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
            router.post(S2_BATCH_URL).mock(
                return_value=httpx.Response(200, json=[None] * len(refs))
            )
            crossref_calls: list[str] = []

            def work(request: httpx.Request) -> httpx.Response:
                crossref_calls.append(str(request.url))
                doi = unquote(str(request.url).rsplit("/", 1)[-1])
                return httpx.Response(
                    200,
                    json={
                        "message": {
                            "DOI": doi,
                            "title": [f"Crossref title {doi}"],
                            "container-title": ["Journal of Crossref"],
                            "abstract": f"Crossref abstract {doi}.",
                            "author": [{"given": "Ada", "family": "Lovelace"}],
                            "published": {"date-parts": [[2022, 5, 1]]},
                        }
                    },
                )

            router.get(re.compile(r"https://api\.crossref\.org/works/.*")).mock(side_effect=work)
            stats = await fetch_reference_metadata(session, citing.id, clients=_clients(h))
        assert len(crossref_calls) == CROSSREF_MAX_PER_PAPER  # at most 20 per paper
        filled = [r for r in refs if r.abstract]
        assert len(filled) == CROSSREF_MAX_PER_PAPER
        assert stats.abstracts_filled == CROSSREF_MAX_PER_PAPER
    await h.aclose()


async def test_pubmed_batch_fills_abstracts_for_pmid_references(db_session: AsyncSession) -> None:
    h = Harness()
    async with db_session as session:
        ref = await _ref_paper(session, pmid="12345678", status=PaperStatus.UNPROCESSED)
        citing = await _citing_with_refs(session, [ref])
        with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
            router.post(S2_BATCH_URL).mock(return_value=httpx.Response(200, json=[None]))
            esummary_calls: list[str] = []
            efetch_calls: list[str] = []

            def esummary(request: httpx.Request) -> httpx.Response:
                esummary_calls.append(str(request.url))
                return httpx.Response(
                    200,
                    json={
                        "result": {
                            "uids": ["12345678"],
                            "12345678": {
                                "uid": "12345678",
                                "title": "PubMed title",
                                "source": "Journal of PubMed",
                                "pubdate": "2021 Jan",
                                "authors": [{"name": "Ada Lovelace"}],
                                "articleids": [
                                    {"idtype": "pubmed", "value": "12345678"},
                                    {"idtype": "doi", "value": "10.5555/pmid"},
                                ],
                            },
                        }
                    },
                )

            def efetch(request: httpx.Request) -> httpx.Response:
                efetch_calls.append(str(request.url))
                xml = (
                    "<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>12345678</PMID>"
                    "<Article><ArticleTitle>PubMed title</ArticleTitle>"
                    "<Abstract><AbstractText>PubMed abstract.</AbstractText></Abstract>"
                    "</Article></MedlineCitation></PubmedArticle></PubmedArticleSet>"
                )
                return httpx.Response(200, content=xml.encode())

            router.get(f"{EUTILS}/esummary.fcgi").mock(side_effect=esummary)
            router.get(f"{EUTILS}/efetch.fcgi").mock(side_effect=efetch)
            stats = await fetch_reference_metadata(session, citing.id, clients=_clients(h))
        assert len(esummary_calls) == 1  # one batch call, not one per pmid
        assert len(efetch_calls) == 1
        await session.refresh(ref)
        assert ref.abstract == "PubMed abstract."
        assert ref.title == "PubMed title"
        assert stats.abstracts_filled == 1
    await h.aclose()


async def test_source_unavailable_defers_instead_of_failing(db_session: AsyncSession) -> None:
    h = Harness()
    async with db_session as session:
        ref = await make_paper(
            session, "ref", doi="10.5555/throttled", status=PaperStatus.UNPROCESSED
        )
        citing = await _citing_with_refs(session, [ref])
        with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
            router.post(S2_BATCH_URL).mock(
                return_value=httpx.Response(429, headers={"Retry-After": "30"})
            )
            with pytest.raises(SourceUnavailable):
                await fetch_reference_metadata(session, citing.id, clients=_clients(h))
        assert ref.metadata_fetched_at is None  # deferred: nothing was marked
    await h.aclose()


# --------------------------------------------------------------- the needs_pdf park path


async def test_needs_pdf_park_path_also_fetches_reference_metadata(
    db_sm: Any, settings: Settings
) -> None:
    h = Harness()
    async with db_sm() as session, session.begin():
        ref = await make_paper(
            session, "ref of a parked paper", doi="10.5555/parked", status=PaperStatus.UNPROCESSED
        )
        ref_id = ref.id
        paper = await make_paper(
            session,
            "paywalled library paper",
            doi="10.5555/citing",
            in_library=True,
            status=PaperStatus.QUEUED,
        )
        session.add(Citation(citing_id=paper.id, cited_id=ref.id, sources=["s2"]))
        await make_item(session, paper)

    with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:

        def batch(request: httpx.Request) -> httpx.Response:
            ids = json.loads(request.content)["ids"]
            entries = {
                "DOI:10.5555/citing": _s2_entry(
                    "c" * 40, "10.5555/citing", title="Citing", abstract="abs"
                ),
                "DOI:10.5555/parked": _s2_entry(
                    "p" * 40, "10.5555/parked", title="Parked ref", abstract="abs"
                ),
            }
            return httpx.Response(200, json=[entries.get(i) for i in ids])

        router.post(S2_BATCH_URL).mock(side_effect=batch)
        router.get(
            re.compile(r"https://api\.semanticscholar\.org/graph/v1/paper/.*/references")
        ).mock(return_value=httpx.Response(200, json={"data": []}))
        clients = _clients(h)
        registry = build_steps(
            settings=settings,
            sessionmaker=db_sm,
            clients=clients,
            pdf_candidates=FakePdfCandidateProvider({}),  # no OA PDF -> park
            blob_store=InMemoryBlobStore(),
        )
        try:
            pipeline = Pipeline(registry)
            dispatcher = Dispatcher(db_sm, pipeline, config=TEST_POLL)
            item_id = await dispatcher.claim_next()
            assert item_id is not None
            result = await dispatcher.process_claimed(item_id)
        finally:
            await registry.aclose()
    assert result is QueueItemState.PARKED
    async with db_sm() as session:
        ref = await session.get(Paper, ref_id)
        assert ref is not None and ref.metadata_fetched_at is not None
        assert ref.abstract == "abs"  # the park-path fetch filled the missing abstract
        item = await get_item(session, item_id)
        assert item.state is QueueItemState.PARKED
    await h.aclose()
