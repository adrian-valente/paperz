"""Tests for GROBID reference matching (``paperz.pipeline.references``; T20, design §4.3/§6.4).

The ``db`` tests seed the citing paper and its citations the way the resolve step (S2) would —
a resolved edge with legacy dict-shaped S2 contexts, an unresolved raw edge — then run
:func:`apply_grobid_references` with a hand-built ``ParsedDocument`` and assert the matching
order (DOI → arXiv → PMID → fuzzy title → raw containment), the contexts merge (dedupe by
sentence, ``source: grobid``, existing S2 contexts kept), stub creation through dedup/upsert,
raw references, idempotency and self-citation skipping. Pure helpers are tested without a DB.
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import QueueItemKind, SectionKind, SourceName
from paperz.contracts.fakes import FakeSourceClient, RecordingEnqueuer, RecordingPublisher
from paperz.contracts.parsing import CitationMention, ParsedDocument, ParsedReference, ParsedSection
from paperz.contracts.pipeline import StepContext, StepResult
from paperz.contracts.sources import ExternalIds, SourceAuthor, SourcePaper, SourceRef
from paperz.core.settings import Settings
from paperz.models.papers import Citation, Paper
from paperz.pipeline.references import (
    GROBID_SOURCE,
    apply_grobid_references,
    context_elements,
    merge_mentions,
    synthesize_raw_reference,
    title_similarity,
)
from paperz.pipeline.steps.resolve import ResolveStep

pytestmark = pytest.mark.db

CITING_DOI = "10.5555/t20-citing"


async def make_citing(session: AsyncSession) -> Paper:
    paper = Paper(doi=CITING_DOI, s2_id=f"{1:040x}", title="The citing paper", year=2024)
    session.add(paper)
    await session.flush()
    return paper


def ref(key: str, **kwargs: object) -> ParsedReference:
    return ParsedReference(key=key, **kwargs)


def mention(
    key: str, sentence: str, kind: SectionKind = SectionKind.METHODS, page: int | None = 3
) -> CitationMention:
    return CitationMention(reference_key=key, sentence=sentence, section_kind=kind, page=page)


def doc(references: list[ParsedReference], mentions: list[CitationMention]) -> ParsedDocument:
    return ParsedDocument(
        title="Citing",
        sections=[ParsedSection(ordinal=0, kind=SectionKind.ABSTRACT, text="Abstract.")],
        references=references,
        mentions=mentions,
    )


# --- pure helpers --------------------------------------------------------------------------------


def test_title_similarity_is_order_aware_sequence_ratio() -> None:
    from paperz.pipeline.references import TITLE_SIMILARITY_THRESHOLD

    assert title_similarity("A study of X", "A study of X") == 1.0
    # Word order matters: an anagram title is not the same title.
    assert title_similarity("Effects of A on B", "Effects of B on A") < TITLE_SIMILARITY_THRESHOLD
    assert title_similarity("Dog bites man", "Man bites dog") < TITLE_SIMILARITY_THRESHOLD
    # Trivial differences (casing, punctuation, an extra subtitle word) still match.
    assert (
        title_similarity(
            "Graph neural networks for molecular property prediction",
            "Graph neural networks for molecular property prediction models",
        )
        >= TITLE_SIMILARITY_THRESHOLD
    )
    assert (
        title_similarity(
            "Graph neural networks for molecular property prediction!",
            "Graph Neural Networks for Molecular Property Prediction",
        )
        >= TITLE_SIMILARITY_THRESHOLD
    )
    assert title_similarity("", "something") == 0.0


def test_synthesize_raw_reference_is_deterministic() -> None:
    r = ref("b1", title="Some title", authors=["Doe J", "Roe R"], year=2020, venue="Nature")
    assert synthesize_raw_reference(r) == "Doe J, Roe R. Some title. (2020). Nature"
    assert synthesize_raw_reference(ref("b2")) is None


def test_context_elements_normalizes_legacy_dict_and_lists() -> None:
    legacy = {
        "s2": {
            "contexts": ["cited in the intro", "used their data"],
            "intents": ["background"],
            "is_influential": True,
        }
    }
    elements = context_elements(legacy)
    assert [e["sentence"] for e in elements] == ["cited in the intro", "used their data"]
    assert all(e["source"] == "s2" for e in elements)
    assert all(e["intents"] == ["background"] and e["is_influential"] is True for e in elements)
    assert all(e["section_kind"] is None and e["page"] is None for e in elements)
    # canonical list passes through (dicts kept, plain strings wrapped)
    assert context_elements([{"sentence": "s", "source": "grobid"}]) == [
        {"sentence": "s", "source": "grobid"}
    ]
    assert context_elements(["plain"]) == [
        {"sentence": "plain", "section_kind": None, "page": None, "source": None}
    ]
    assert context_elements({}) == []  # sprint-1 default
    assert context_elements(None) == []
    assert context_elements(42) == []


def test_merge_mentions_dedupes_by_sentence() -> None:
    elements = [{"sentence": "already there", "section_kind": None, "page": None, "source": "s2"}]
    added = merge_mentions(
        elements,
        [
            mention("b1", "already there"),
            mention("b1", "New sentence one.", page=7),
            mention("b2", "New sentence one."),  # duplicate within mentions
        ],
    )
    assert added == 1
    assert elements[-1] == {
        "sentence": "New sentence one.",
        "section_kind": "methods",
        "page": 7,
        "source": GROBID_SOURCE,
    }


# --- db: matching --------------------------------------------------------------------------------


async def test_matches_existing_edge_by_doi_and_merges_contexts(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    cited = Paper(doi="10.1126/science.aao5213", title="Cited by DOI", year=2019)
    db_session.add(cited)
    await db_session.flush()
    edge = Citation(
        citing_id=citing.id,
        cited_id=cited.id,
        sources=["s2"],
        contexts={"s2": {"contexts": ["S2 context sentence."], "intents": ["uses_data"]}},
    )
    db_session.add(edge)
    await db_session.flush()

    d = doc(
        [ref("b0", doi="10.1126/science.aao5213", title="Whatever", year=2019)],
        [
            mention("b0", "We follow their approach.", SectionKind.INTRO, 2),
            mention("b0", "We follow their approach."),
        ],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 1 and stats.edges_created == 0

    await db_session.refresh(edge)
    assert set(edge.sources) == {"s2", GROBID_SOURCE}
    elements = context_elements(edge.contexts)
    sentences = [e["sentence"] for e in elements]
    assert "S2 context sentence." in sentences  # existing S2 context kept
    assert "We follow their approach." in sentences
    grobid_elements = [e for e in elements if e["source"] == GROBID_SOURCE]
    assert len(grobid_elements) == 1  # duplicate mention deduped by sentence
    assert grobid_elements[0]["section_kind"] == "intro" and grobid_elements[0]["page"] == 2
    s2_elements = [e for e in elements if e["source"] == "s2"]
    assert s2_elements[0]["intents"] == ["uses_data"]  # legacy extras preserved


async def test_matches_by_arxiv_and_pmid(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    by_arxiv = Paper(arxiv_id="1808.04444", title="ArXiv cited", year=2018)
    by_pmid = Paper(pmid="12345678", title="PubMed cited", year=2010)
    db_session.add_all([by_arxiv, by_pmid])
    await db_session.flush()
    for cited in (by_arxiv, by_pmid):
        db_session.add(
            Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"], contexts={})
        )
    await db_session.flush()

    d = doc(
        [ref("b1", arxiv_id="1808.04444"), ref("b2", pmid="12345678")],
        [mention("b1", "arXiv mention."), mention("b2", "pmid mention.")],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 2
    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    assert len(edges) == 2
    for e in edges:
        assert GROBID_SOURCE in e.sources
        assert [c["sentence"] for c in context_elements(e.contexts)] in (
            ["arXiv mention."],
            ["pmid mention."],
        )


async def test_matches_by_fuzzy_title_and_year(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    cited = Paper(title="Graph Neural Networks for Molecular Property Prediction", year=2021)
    db_session.add(cited)
    await db_session.flush()
    db_session.add(Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"], contexts={}))
    await db_session.flush()

    d = doc(
        [ref("b9", title="Graph neural networks for molecular property prediction!", year=2022)],
        [mention("b9", "Fuzzy mention.")],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 1
    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    assert len(edges) == 1 and edges[0].cited_id == cited.id


async def test_fuzzy_title_rejects_wrong_year(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    cited = Paper(title="Some very similar title here", year=2015)
    db_session.add(cited)
    await db_session.flush()
    d = doc([ref("b1", title="Some very similar title here", year=2024)], [])
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    # year differs by 9 > tolerance and there is no id: no match, and no id -> raw reference
    assert stats.matched_edges == 0
    assert stats.raw_edges_created == 1


async def test_unmatched_ref_with_doi_creates_stub_via_upsert(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    d = doc(
        [
            ref(
                "b5",
                doi="10.9999/new.study",
                title="A brand new study",
                authors=["Doe J"],
                year=2023,
            )
        ],
        [mention("b5", "We compare with the new study.", page=9)],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=1)
    assert stats.stubs_created == 1 and stats.edges_created == 1

    stub = (
        await db_session.execute(select(Paper).where(Paper.doi == "10.9999/new.study"))
    ).scalar_one()
    assert stub.discovered_from == citing.id
    assert stub.min_depth == 2  # depth + 1, mirroring the resolve step
    assert stub.title == "A brand new study"
    edge = (
        await db_session.execute(select(Citation).where(Citation.citing_id == citing.id))
    ).scalar_one()
    assert edge.cited_id == stub.id and edge.sources == [GROBID_SOURCE]
    elements = context_elements(edge.contexts)
    assert elements == [
        {
            "sentence": "We compare with the new study.",
            "section_kind": "methods",
            "page": 9,
            "source": GROBID_SOURCE,
        }
    ]


async def test_unmatched_ref_without_ids_becomes_raw_citation(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    d = doc(
        [
            ref(
                "b7",
                title="An old unresolvable study",
                authors=["Smith A"],
                year=1999,
                venue="Old J",
            )
        ],
        [mention("b7", "As shown before.")],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.raw_edges_created == 1
    edge = (
        await db_session.execute(select(Citation).where(Citation.citing_id == citing.id))
    ).scalar_one()
    assert edge.cited_id is None
    assert edge.raw_reference == "Smith A. An old unresolvable study. (1999). Old J"
    assert edge.sources == [GROBID_SOURCE]
    assert [e["sentence"] for e in context_elements(edge.contexts)] == ["As shown before."]


async def test_raw_string_from_grobid_is_kept_and_deduped(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    raw = "Doe J (2020). Some study. Nature 123."
    db_session.add(
        Citation(
            citing_id=citing.id, cited_id=None, raw_reference=raw, sources=["crossref"], contexts={}
        )
    )
    await db_session.flush()
    d = doc([ref("b3", raw=raw)], [mention("b3", "Cited raw.")])
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 1 and stats.raw_edges_created == 0
    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    assert len(edges) == 1  # no duplicate
    assert set(edges[0].sources) == {"crossref", GROBID_SOURCE}


async def test_existing_raw_edge_is_upgraded_by_title_containment(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    raw = "Smith A, Doe J (2018). On the origin of things. Science 1:1."
    db_session.add(
        Citation(
            citing_id=citing.id, cited_id=None, raw_reference=raw, sources=["crossref"], contexts={}
        )
    )
    await db_session.flush()
    d = doc(
        [ref("b4", title="On the origin of things", year=2018)],
        [mention("b4", "Origin mention.")],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 1 and stats.edges_created == 0 and stats.stubs_created == 0
    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    assert len(edges) == 1 and edges[0].cited_id is None  # still the raw edge, merged


async def test_resolves_to_existing_library_paper_without_creating_a_stub(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    existing = Paper(doi="10.7777/known", title="Known paper", year=2020)
    db_session.add(existing)
    await db_session.flush()
    d = doc(
        [ref("b2", doi="10.7777/known", title="Known paper", year=2020)],
        [mention("b2", "Known mention.")],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.edges_created == 1 and stats.stubs_created == 0
    papers = (
        (await db_session.execute(select(Paper).where(Paper.doi == "10.7777/known")))
        .scalars()
        .all()
    )
    assert len(papers) == 1  # no duplicate paper
    edge = (
        await db_session.execute(select(Citation).where(Citation.citing_id == citing.id))
    ).scalar_one()
    assert edge.cited_id == existing.id


async def test_self_citation_is_skipped(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    d = doc([ref("b1", doi=CITING_DOI, title="The citing paper", year=2024)], [])
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.self_citations_skipped == 1
    assert (
        await db_session.execute(select(Citation).where(Citation.citing_id == citing.id))
    ).scalars().all() == []


async def test_rerun_is_idempotent(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    cited = Paper(doi="10.1126/science.aao5213", title="Cited by DOI", year=2019)
    db_session.add(cited)
    await db_session.flush()
    db_session.add(
        Citation(
            citing_id=citing.id,
            cited_id=cited.id,
            sources=["s2"],
            contexts={"s2": {"contexts": ["S2 ctx."]}},
        )
    )
    await db_session.flush()
    d = doc(
        [
            ref("b0", doi="10.1126/science.aao5213", title="Cited by DOI", year=2019),
            ref(
                "b5",
                doi="10.9999/new.study",
                title="A brand new study",
                authors=["Doe J"],
                year=2023,
            ),
            ref("b7", title="An old unresolvable study", authors=["Smith A"], year=1999),
        ],
        [
            mention("b0", "Mention zero."),
            mention("b5", "Mention five."),
            mention("b7", "Mention seven."),
        ],
    )
    await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    stats2 = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)

    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    assert len(edges) == 3  # one matched + stub edge + raw edge, no duplicates
    assert stats2.matched_edges == 3 and stats2.edges_created == 0 and stats2.stubs_created == 0
    assert stats2.raw_edges_created == 0
    by_cited = {e.cited_id: e for e in edges if e.cited_id}
    for e in edges:
        elements = context_elements(e.contexts)
        sentences = [c["sentence"] for c in elements]
        assert len(sentences) == len(set(sentences))  # no duplicate contexts
        assert GROBID_SOURCE in e.sources
    assert "S2 ctx." in [c["sentence"] for c in context_elements(by_cited[cited.id].contexts)]
    # the stub is still there exactly once
    assert (
        len(
            (await db_session.execute(select(Paper).where(Paper.doi == "10.9999/new.study")))
            .scalars()
            .all()
        )
        == 1
    )


async def test_edge_found_via_alias_is_merged_not_duplicated(db_session: AsyncSession) -> None:
    """The reference's arXiv id is only in ``paper_aliases`` of an already-cited paper: step 1a
    (id columns of cited papers) misses it, ``find_existing`` resolves it via the alias, and the
    existing edge is merged through ``edge_by_cited_id`` instead of creating a duplicate."""
    from paperz.contracts.sources import IdKind
    from paperz.models.papers import PaperAlias

    citing = await make_citing(db_session)
    cited = Paper(s2_id=f"{9:040x}", title="Alias target", year=2020)
    db_session.add(cited)
    await db_session.flush()
    db_session.add(PaperAlias(paper_id=cited.id, kind=IdKind.ARXIV, value="2001.00001"))
    db_session.add(Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"], contexts={}))
    await db_session.flush()

    d = doc([ref("b1", arxiv_id="2001.00001")], [mention("b1", "Alias mention.")])
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    assert len(edges) == 1
    assert stats.matched_edges == 1 and stats.edges_created == 0 and stats.stubs_created == 0
    assert [c["sentence"] for c in context_elements(edges[0].contexts)] == ["Alias mention."]


# --- reprocess: resolve re-run on a paper whose edges carry parse-written list contexts ----------


async def test_resolve_rerun_after_parse_merges_into_list_contexts(
    db_session: AsyncSession, settings: Settings
) -> None:
    """A reprocess that re-runs ``resolve`` on an already-parsed paper must not crash on the
    canonical list-shaped ``citations.contexts`` the parse step wrote (review finding 1): the
    S2 contexts merge in as list elements and the GROBID elements are kept."""
    citing = Paper(doi="10.5555/t20-rerun", title="Rerun seed", year=2024)
    cited = Paper(doi="10.5555/t20-rerun-cited", title="Cited paper", year=2020)
    db_session.add_all([citing, cited])
    await db_session.flush()
    # What the parse step leaves on the edge: list-shaped contexts with a grobid element.
    db_session.add(
        Citation(
            citing_id=citing.id,
            cited_id=cited.id,
            sources=["grobid"],
            contexts=[
                {
                    "sentence": "We follow their approach.",
                    "section_kind": "methods",
                    "page": 3,
                    "source": "grobid",
                }
            ],
        )
    )
    await db_session.flush()

    s2_record = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi="10.5555/t20-rerun", s2_id=f"{3:040x}"),
        title="Rerun seed",
        authors=[SourceAuthor(name="Seed Author")],
        year=2024,
        references=[
            SourceRef(
                ids=ExternalIds(doi="10.5555/t20-rerun-cited"),
                title="Cited paper",
                year=2020,
                contexts=["S2 says this is background."],
                intents=["background"],
            )
        ],
    )
    step = ResolveStep(
        clients={SourceName.S2: FakeSourceClient(SourceName.S2, [s2_record])}, settings=settings
    )
    ctx = StepContext(
        paper_id=citing.id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=0,
        exploration_run_id=None,
        session=db_session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )
    result = await step.run(ctx)
    assert result == StepResult.proceed()

    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    assert len(edges) == 1  # merged, not duplicated
    edge = edges[0]
    assert isinstance(edge.contexts, list)
    sentences = [e["sentence"] for e in edge.contexts if isinstance(e, dict)]
    assert "We follow their approach." in sentences  # grobid element kept
    assert "S2 says this is background." in sentences  # s2 context merged as an element
    assert set(edge.sources) == {"s2", "grobid"}
    s2_elements = [e for e in edge.contexts if isinstance(e, dict) and e.get("source") == "s2"]
    assert s2_elements and s2_elements[0]["intents"] == ["background"]
