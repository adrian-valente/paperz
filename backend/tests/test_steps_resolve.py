"""Unit tests for the ``resolve`` step (``paperz.pipeline.steps.resolve``; ).

The step runs against the rolled-back ``db_session`` with fake source clients
(``contracts.fakes``); the URL-only path mocks the publisher page with respx using the recorded
HTML pages under ``tests/pages/``. No live network.
"""

import uuid
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ArtifactKind, PaperStatus, QueueItemKind, SourceName
from paperz.contracts.fakes import (
    FakeSourceClient,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.pipeline import StepContext
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    SourceAuthor,
    SourcePaper,
    SourceRef,
    SourceUnavailable,
)
from paperz.core.settings import Settings
from paperz.models.papers import Artifact, Citation, Paper
from paperz.pipeline.base import PermanentStepError
from paperz.pipeline.steps.resolve import ResolveStep, fillin_targets

pytestmark = pytest.mark.db

PAGES_DIR = Path(__file__).parent / "pages"

SEED_DOI = "10.5555/t7-seed"
S2_ID = f"{2:040x}"


def make_ctx(
    session: AsyncSession,
    paper_id: uuid.UUID,
    *,
    run_id: uuid.UUID | None = None,
) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        session=session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )


async def re_paper(session: AsyncSession, paper_id: uuid.UUID) -> Paper:
    return (await session.execute(select(Paper).where(Paper.id == paper_id))).scalar_one()


def seed_record() -> SourcePaper:
    """An S2 record for the seed: no venue (the Crossref fill-in provides it), three references:
    one with DOI+S2 ids and contexts/intents, one with only an arXiv id, one with no id at all."""
    refs = [
        SourceRef(
            ids=ExternalIds(doi="10.5555/t7-r1", s2_id=f"{1:040x}"),
            title="Ref one",
            year=2020,
            authors=["Ann Author"],
            contexts=["cited in the intro"],
            intents=["background"],
            is_influential=True,
        ),
        SourceRef(
            ids=ExternalIds(arxiv_id="2301.00001"),
            title="Ref two",
            year=2023,
            authors=["Bob Author"],
        ),
        SourceRef(
            ids=ExternalIds(),
            raw="Doe, J. Mystery title. 2019.",
            title="Mystery title",
            year=2019,
            authors=["Jane Doe"],
        ),
    ]
    return SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=SEED_DOI, s2_id=S2_ID),
        title="Seed paper",
        authors=[SourceAuthor(name="Seed Author", s2_author_id="100")],
        year=2024,
        abstract="An abstract",
        landing_url=f"https://doi.org/{SEED_DOI}",
        references=refs,
    )


async def test_resolve_gathers_metadata_and_stores_citations(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = Paper(doi=SEED_DOI, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    s2 = FakeSourceClient(SourceName.S2, [seed_record()])
    crossref = FakeSourceClient(
        SourceName.CROSSREF,
        [
            SourcePaper(
                source=SourceName.CROSSREF,
                ids=ExternalIds(doi=SEED_DOI),
                venue="Crossref venue",
                year=2024,
            )
        ],
    )
    step = ResolveStep(
        clients={SourceName.S2: s2, SourceName.CROSSREF: crossref}, settings=settings
    )

    result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    assert row.title == "Seed paper"
    assert row.abstract == "An abstract"
    assert row.s2_id == S2_ID
    # The S2 record had no venue: the Crossref fill-in filled it.
    assert row.venue == "Crossref venue"
    assert row.field_sources is not None
    assert row.field_sources["title"] == SourceName.S2
    assert row.field_sources["venue"] == SourceName.CROSSREF
    assert row.citation_key is not None

    citations = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(citations) == 3
    resolved = [c for c in citations if c.cited_id is not None]
    raw = [c for c in citations if c.cited_id is None]
    assert len(resolved) == 2
    assert len(raw) == 1
    assert raw[0].raw_reference == "Doe, J. Mystery title. 2019."
    assert raw[0].sources == [SourceName.S2.value]

    stubs = [await re_paper(db_session, c.cited_id) for c in resolved]  # type: ignore[arg-type]
    by_doi = {s.doi: s for s in stubs if s.doi}
    by_arxiv = {s.arxiv_id: s for s in stubs if s.arxiv_id}
    r1 = by_doi["10.5555/t7-r1"]
    r2 = by_arxiv["2301.00001"]
    for stub in (r1, r2):
        assert stub.discovered_from == paper.id
        assert stub.status == PaperStatus.UNPROCESSED  # a reference: never enqueued
        assert stub.citation_key is not None
    assert r1.title == "Ref one"
    assert r1.year == 2020
    edge = next(c for c in resolved if c.cited_id == r1.id)
    assert edge.sources == [SourceName.S2.value]
    assert edge.contexts["s2"]["contexts"] == ["cited in the intro"]
    assert edge.contexts["s2"]["intents"] == ["background"]
    assert edge.contexts["s2"]["is_influential"] is True


async def test_resolve_is_idempotent(db_session: AsyncSession, settings: Settings) -> None:
    paper = Paper(doi=SEED_DOI, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    s2 = FakeSourceClient(SourceName.S2, [seed_record()])
    step = ResolveStep(clients={SourceName.S2: s2}, settings=settings)

    await step.run(make_ctx(db_session, paper.id))
    await step.run(make_ctx(db_session, paper.id))

    citations = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(citations) == 3  # no duplicates on the second run
    resolved = [c for c in citations if c.cited_id is not None]
    assert all(c.sources == [SourceName.S2.value] for c in resolved)
    papers = (await db_session.execute(select(Paper))).scalars().all()
    assert len(papers) == 1 + 2  # seed + two stubs, no duplicates


async def test_resolve_url_only_paper_reads_landing_page_meta(
    db_session: AsyncSession, settings: Settings
) -> None:
    url = "https://publisher.example/articles/s41586-017-0001-x"
    paper = Paper(status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    db_session.add(
        Artifact(paper_id=paper.id, kind=ArtifactKind.LANDING_URL, url=url, source=SourceName.HUMAN)
    )
    await db_session.flush()
    doi = "10.1038/s41586-017-0001-x"  # citation_doi of tests/pages/publisher_doi.html
    s2 = FakeSourceClient(
        SourceName.S2,
        [SourcePaper(source=SourceName.S2, ids=ExternalIds(doi=doi), title="From meta", year=2017)],
    )
    step = ResolveStep(clients={SourceName.S2: s2}, settings=settings)

    with respx.mock(assert_all_called=False) as router:
        router.get(url).mock(
            return_value=httpx.Response(
                200,
                content=(PAGES_DIR / "publisher_doi.html").read_bytes(),
                headers={"content-type": "text/html; charset=utf-8"},
            )
        )
        result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    assert row.doi == doi
    assert row.title == "From meta"
    assert row.year == 2017


async def test_resolve_url_only_paper_without_meta_fails_the_item(
    db_session: AsyncSession, settings: Settings
) -> None:
    url = "https://publisher.example/articles/no-meta"
    paper = Paper(status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    db_session.add(
        Artifact(paper_id=paper.id, kind=ArtifactKind.LANDING_URL, url=url, source=SourceName.HUMAN)
    )
    await db_session.flush()
    step = ResolveStep(clients={SourceName.S2: FakeSourceClient(SourceName.S2)}, settings=settings)

    with respx.mock(assert_all_called=False) as router:
        router.get(url).mock(
            return_value=httpx.Response(
                200,
                content=(PAGES_DIR / "no_meta.html").read_bytes(),
                headers={"content-type": "text/html; charset=utf-8"},
            )
        )
        # No identifier, and the page carries no title/authors either: a permanent, user-facing
        # failure (never a ValueError with a paper id).
        with pytest.raises(
            PermanentStepError, match=r"No paper metadata found on publisher\.example"
        ):
            await step.run(make_ctx(db_session, paper.id))


async def test_resolve_paper_without_ids_or_url_fails(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = Paper(title="Nothing to resolve", status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    step = ResolveStep(clients={SourceName.S2: FakeSourceClient(SourceName.S2)}, settings=settings)
    with pytest.raises(ValueError, match="no external identifier and no landing URL"):
        await step.run(make_ctx(db_session, paper.id))


class _UnavailableS2(FakeSourceClient):
    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        raise SourceUnavailable(SourceName.S2, retry_after_s=30.0)


async def test_resolve_propagates_source_unavailable(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = Paper(doi=SEED_DOI, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    step = ResolveStep(clients={SourceName.S2: _UnavailableS2(SourceName.S2)}, settings=settings)
    with pytest.raises(SourceUnavailable):
        await step.run(make_ctx(db_session, paper.id))


async def test_resolve_merges_duplicate_discovered_via_new_id(
    db_session: AsyncSession, settings: Settings
) -> None:
    other = Paper(doi="10.5555/t7-dup", title="Existing row owning the DOI")
    paper = Paper(s2_id=f"{7:040x}", status=PaperStatus.QUEUED)
    db_session.add_all([other, paper])
    await db_session.flush()
    record = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi="10.5555/t7-dup", s2_id=f"{7:040x}"),
        title="Canonical title",
        authors=[SourceAuthor(name="Canon Author")],
        year=2022,
        references=[
            SourceRef(
                ids=ExternalIds(doi="10.5555/t7-r9"),
                title="R9",
                authors=["A B"],
                year=2021,
            )
        ],
    )
    step = ResolveStep(
        clients={SourceName.S2: FakeSourceClient(SourceName.S2, [record])}, settings=settings
    )

    result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    survivors = (
        (await db_session.execute(select(Paper).where(Paper.doi == "10.5555/t7-dup")))
        .scalars()
        .all()
    )
    assert len(survivors) == 1  # the duplicate row was merged away
    survivor = survivors[0]
    # upsert never overwrites non-empty fields: the surviving row keeps its own title and
    # gains the S2 id from the merged-away row.
    assert survivor.title == "Existing row owning the DOI"
    assert survivor.s2_id == f"{7:040x}"
    citations = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == survivor.id)))
        .scalars()
        .all()
    )
    assert len(citations) == 1
    assert citations[0].cited_id is not None
    stub = await re_paper(db_session, citations[0].cited_id)
    assert stub.doi == "10.5555/t7-r9"
    assert stub.discovered_from == survivor.id


async def test_resolve_keeps_ids_when_no_source_knows_them(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = Paper(doi="10.5555/t7-unknown", status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    step = ResolveStep(clients={SourceName.S2: FakeSourceClient(SourceName.S2)}, settings=settings)
    result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    assert row.doi == "10.5555/t7-unknown"
    # R7: no source described this paper, so it has neither title nor author and carries no
    # citation key (NULL) — a placeholder key is only assigned once metadata allows one.
    assert row.citation_key is None
    citations = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    assert citations == []


async def test_resolve_uses_arxiv_fillin_for_arxiv_id(
    db_session: AsyncSession, settings: Settings
) -> None:
    arxiv_id = "2401.00002"
    paper = Paper(arxiv_id=arxiv_id, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    s2 = FakeSourceClient(
        SourceName.S2,
        [
            SourcePaper(
                source=SourceName.S2,
                ids=ExternalIds(arxiv_id=arxiv_id),
                title="S2 title",
                year=2024,
            )
        ],
    )
    arxiv = FakeSourceClient(
        SourceName.ARXIV,
        [
            SourcePaper(
                source=SourceName.ARXIV,
                ids=ExternalIds(arxiv_id=arxiv_id),
                abstract="arXiv abstract",
            )
        ],
    )
    step = ResolveStep(clients={SourceName.S2: s2, SourceName.ARXIV: arxiv}, settings=settings)
    result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    assert row.title == "S2 title"
    assert row.abstract == "arXiv abstract"
    assert row.field_sources is not None and row.field_sources["abstract"] == SourceName.ARXIV
    assert ("get_paper", Identifier(kind=IdKind.ARXIV, value=arxiv_id)) in arxiv.calls


def test_fillin_targets_follow_the_identifiers_the_paper_has() -> None:
    ids = ExternalIds(doi="10.1101/2020.01.01.1", arxiv_id="2101.00001", pmid="123")
    assert fillin_targets(ids) == [
        (SourceName.BIORXIV, Identifier(kind=IdKind.DOI, value="10.1101/2020.01.01.1")),
        (SourceName.CROSSREF, Identifier(kind=IdKind.DOI, value="10.1101/2020.01.01.1")),
        # DataCite comes after Crossref for a DOI (only asked when Crossref left fields missing).
        (SourceName.DATACITE, Identifier(kind=IdKind.DOI, value="10.1101/2020.01.01.1")),
        (SourceName.ARXIV, Identifier(kind=IdKind.ARXIV, value="2101.00001")),
        (SourceName.PUBMED, Identifier(kind=IdKind.PMID, value="123")),
    ]
    assert fillin_targets(ExternalIds(s2_id=f"{3:040x}")) == []


class _RecordingS2(FakeSourceClient):
    """Records ``get_papers`` batch calls separately from the per-id ``get_paper`` loop."""

    def __init__(self, papers: list[SourcePaper] | None = None) -> None:
        super().__init__(SourceName.S2, papers)
        self.batch_calls: list[list[Identifier]] = []

    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        self.batch_calls.append(list(identifiers))
        return [self._papers.get(i) for i in identifiers]


async def test_resolve_uses_embedded_references_in_one_batch_without_references_call(
    db_session: AsyncSession, settings: Settings
) -> None:
    """B1: the S2 batch record's embedded reference list is stored directly; no
    ``GET /references`` call is made, and fill-ins are skipped when S2 answered fully."""
    paper = Paper(doi=SEED_DOI, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    record = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=SEED_DOI, s2_id=S2_ID),
        title="Seed paper",
        authors=[SourceAuthor(name="Seed Author", s2_author_id="100")],
        year=2024,
        venue="S2 venue",
        abstract="An abstract",
        landing_url=f"https://doi.org/{SEED_DOI}",
        references=[
            SourceRef(ids=ExternalIds(doi="10.5555/t7-emb1"), title="Embedded ref", year=2020)
        ],
    )
    s2 = _RecordingS2([record])
    crossref = FakeSourceClient(SourceName.CROSSREF)
    step = ResolveStep(
        clients={SourceName.S2: s2, SourceName.CROSSREF: crossref}, settings=settings
    )

    result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    assert len(s2.batch_calls) == 1  # exactly one S2 batch call for the paper
    assert ("get_references", Identifier(kind=IdKind.DOI, value=SEED_DOI)) not in s2.calls
    assert all(call[0] != "get_references" for call in s2.calls)
    # S2 answered title/authors/year/venue/abstract/landing_url: no fill-in request at all.
    assert crossref.calls == []
    citations = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(citations) == 1 and citations[0].cited_id is not None


async def test_resolve_falls_back_to_references_endpoint_when_embedded_list_absent(
    db_session: AsyncSession, settings: Settings
) -> None:
    """B1: when the S2 record carries no reference list (``references is None``), the step falls
    back to ``get_references`` (the ``/references`` endpoint)."""

    class _FallbackS2(_RecordingS2):
        async def get_references(self, identifier: Identifier) -> list[SourceRef] | None:
            self.calls.append(("get_references", identifier))
            return [
                SourceRef(ids=ExternalIds(doi="10.5555/t7-fb1"), title="Fallback ref", year=2021)
            ]

    paper = Paper(doi=SEED_DOI, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    record = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=SEED_DOI, s2_id=S2_ID),
        title="Seed paper",
        authors=[SourceAuthor(name="Seed Author")],
        year=2024,
        venue="S2 venue",
        abstract="An abstract",
        landing_url=f"https://doi.org/{SEED_DOI}",
        references=None,  # embedded list absent
    )
    s2 = _FallbackS2([record])
    step = ResolveStep(clients={SourceName.S2: s2}, settings=settings)

    result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    assert ("get_references", Identifier(kind=IdKind.DOI, value=SEED_DOI)) in s2.calls
    citations = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(citations) == 1
    stub = await re_paper(db_session, citations[0].cited_id)  # type: ignore[arg-type]
    assert stub.doi == "10.5555/t7-fb1"


async def test_resolve_calls_fillin_only_for_missing_fields(
    db_session: AsyncSession, settings: Settings
) -> None:
    """B1: a fill-in source is called only when fields it can supply are still missing after S2
    (here: the abstract), and a later fill-in is skipped once the earlier one filled them."""
    paper = Paper(doi=SEED_DOI, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    s2_record = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=SEED_DOI, s2_id=S2_ID),
        title="Seed paper",
        authors=[SourceAuthor(name="Seed Author")],
        year=2024,
        # no venue, no abstract
    )
    crossref = FakeSourceClient(
        SourceName.CROSSREF,
        [
            SourcePaper(
                source=SourceName.CROSSREF,
                ids=ExternalIds(doi=SEED_DOI),
                venue="Crossref venue",
                abstract="Crossref abstract",
            )
        ],
    )
    arxiv = FakeSourceClient(SourceName.ARXIV)
    step = ResolveStep(
        clients={
            SourceName.S2: _RecordingS2([s2_record]),
            SourceName.CROSSREF: crossref,
            SourceName.ARXIV: arxiv,
        },
        settings=settings,
    )

    result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    assert row.venue == "Crossref venue" and row.abstract == "Crossref abstract"
    # Crossref was called (venue/abstract were missing); arXiv was not needed afterwards —
    # the paper has no arXiv id anyway, so it is not a fill-in target here.
    assert crossref.calls and arxiv.calls == []
