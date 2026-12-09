"""Tests for the GROBID ↔ existing-edge matching fixes (PR "resolve unresolved references",
``paperz.pipeline.references``): a GROBID reference that is the same paper as an already-resolved
S2 edge must attach to that edge instead of creating a raw citation — via canonical title
normalization (punctuation, ``&`` vs ``and``, casing) and the author/year-corroborated secondary
match for titles below the fuzzy threshold (the Mikolov case). Never two citations to the same
cited paper. db tests; no network.
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SectionKind
from paperz.contracts.parsing import CitationMention, ParsedDocument, ParsedReference, ParsedSection
from paperz.models.papers import Author, Citation, Paper, PaperAuthor
from paperz.pipeline.references import GROBID_SOURCE, apply_grobid_references, context_elements

pytestmark = pytest.mark.db

MIKOLOV_FULL = "Distributed representations of words and phrases and their compositionality"


def ref(key: str, **kwargs: object) -> ParsedReference:
    return ParsedReference(key=key, **kwargs)


def mention(key: str, sentence: str) -> CitationMention:
    return CitationMention(
        reference_key=key, sentence=sentence, section_kind=SectionKind.INTRO, page=2
    )


def doc(references: list[ParsedReference], mentions: list[CitationMention]) -> ParsedDocument:
    return ParsedDocument(
        title="Citing",
        sections=[ParsedSection(ordinal=0, kind=SectionKind.ABSTRACT, text="Abstract.")],
        references=references,
        mentions=mentions,
    )


async def make_citing(session: AsyncSession) -> Paper:
    paper = Paper(doi="10.5555/pr-citing", s2_id=f"{1:040x}", title="The citing paper", year=2024)
    session.add(paper)
    await session.flush()
    return paper


async def add_cited_with_first_author(
    session: AsyncSession,
    *,
    title: str,
    year: int | None,
    first_author: str,
    doi: str | None = None,
) -> Paper:
    paper = Paper(doi=doi, title=title, year=year)
    session.add(paper)
    await session.flush()
    author = Author(name=first_author)
    session.add(author)
    await session.flush()
    session.add(PaperAuthor(paper_id=paper.id, author_id=author.id, position=0))
    await session.flush()
    return paper


async def edges_of(session: AsyncSession, citing_id: uuid.UUID) -> list[Citation]:
    rows = (
        (await session.execute(select(Citation).where(Citation.citing_id == citing_id)))
        .scalars()
        .all()
    )
    return list(rows)


async def test_grobid_ref_with_truncated_title_attaches_to_s2_edge(
    db_session: AsyncSession,
) -> None:
    """The live Mikolov case: S2 gave a resolved edge for the word2vec paper; GROBID's reference
    carries only the truncated title "Distributed representations of words and phrases". The
    secondary (author/year-corroborated) title match must attach it to the existing edge instead
    of creating a raw citation."""
    citing = await make_citing(db_session)
    cited = await add_cited_with_first_author(
        db_session,
        title=MIKOLOV_FULL,
        year=2013,
        first_author="Tomas Mikolov",
        doi="10.5555/mikolov",
    )
    db_session.add(Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"], contexts={}))
    await db_session.flush()

    d = doc(
        [
            ref(
                "b7",
                title="Distributed representations of words and phrases",
                authors=["Tomas Mikolov", "Kai Chen", "Greg Corrado", "Jeffrey Dean"],
                year=2013,
            )
        ],
        [mention("b7", "We use their word embeddings.")],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 1
    assert stats.raw_edges_created == 0 and stats.edges_created == 0 and stats.stubs_created == 0
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 1
    assert edges[0].cited_id == cited.id
    assert GROBID_SOURCE in edges[0].sources
    assert [e["sentence"] for e in context_elements(edges[0].contexts)] == [
        "We use their word embeddings."
    ]


async def test_grobid_ref_with_ampersand_and_punctuation_attaches_to_s2_edge(
    db_session: AsyncSession,
) -> None:
    """Canonical normalization: "Distributed Representations of Words & Phrases!" (GROBID style)
    must match the stored "... and their compositionality" via the corroborated secondary rule."""
    citing = await make_citing(db_session)
    cited = await add_cited_with_first_author(
        db_session, title=MIKOLOV_FULL, year=2013, first_author="Tomas Mikolov"
    )
    db_session.add(Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"], contexts={}))
    await db_session.flush()

    d = doc(
        [
            ref(
                "b3",
                title="Distributed Representations of Words & Phrases!",
                authors=["T Mikolov"],
                year=2014,  # preprint vs published: within ±1
            )
        ],
        [mention("b3", "Embeddings help.")],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 1 and stats.raw_edges_created == 0
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 1 and edges[0].cited_id == cited.id


async def test_close_title_with_different_first_author_does_not_attach(
    db_session: AsyncSession,
) -> None:
    """A close title (containment) with a *different* first-author surname must not attach to the
    edge — it becomes its own raw citation instead (no wrong-edge attach)."""
    citing = await make_citing(db_session)
    cited = await add_cited_with_first_author(
        db_session, title=MIKOLOV_FULL, year=2013, first_author="Tomas Mikolov"
    )
    db_session.add(Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"], contexts={}))
    await db_session.flush()

    d = doc(
        [
            ref(
                "b9",
                title="Distributed representations of words and phrases",
                authors=["Someone Else"],
                year=2013,
            )
        ],
        [mention("b9", "Mention.")],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 0
    assert stats.raw_edges_created == 1  # own raw citation, not the wrong edge
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 2
    resolved = [e for e in edges if e.cited_id == cited.id]
    raw = [e for e in edges if e.cited_id is None]
    assert len(resolved) == 1 and len(raw) == 1
    assert context_elements(resolved[0].contexts) == []  # mentions went to the raw edge


async def test_superset_title_without_ref_authors_does_not_attach(
    db_session: AsyncSession,
) -> None:
    """Strict title rule: when either first-author surname is unknown, a loose (contained or
    below-threshold) title must NOT attach — there is no year-only fallback on loose titles. The
    reference stays raw and the resolution pass can find the right paper."""
    citing = await make_citing(db_session)
    cited = await add_cited_with_first_author(
        db_session, title=MIKOLOV_FULL, year=2013, first_author="Tomas Mikolov"
    )
    db_session.add(Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"], contexts={}))
    await db_session.flush()

    # No authors on the reference: even the truncated (contained) title does not attach.
    d = doc([ref("b2", title="Distributed representations of words and phrases", year=2013)], [])
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 0
    assert stats.raw_edges_created == 1
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 2
    assert sum(1 for e in edges if e.cited_id == cited.id) == 1
    assert sum(1 for e in edges if e.cited_id is None) == 1


async def test_superset_title_longer_than_stored_does_not_attach_even_with_author(
    db_session: AsyncSession,
) -> None:
    """The truncation containment runs in one direction only: the *reference's* title must be
    the shorter, contained one. A reference title LONGER than the stored title ("X in French" vs
    the stored "X") is a different work and never attaches, even with the same first author."""
    citing = await make_citing(db_session)
    cited = await add_cited_with_first_author(
        db_session, title="Attention is all you need", year=2017, first_author="Ashish Vaswani"
    )
    db_session.add(Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"], contexts={}))
    await db_session.flush()

    d = doc(
        [
            ref(
                "b1",
                title="Attention is all you need in French",
                authors=["Ashish Vaswani"],
                year=2018,
            )
        ],
        [mention("b1", "See the French variant.")],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 0
    assert stats.raw_edges_created == 1
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 2
    assert sum(1 for e in edges if e.cited_id == cited.id) == 1
    assert sum(1 for e in edges if e.cited_id is None) == 1


async def test_two_grobid_refs_to_the_same_paper_create_one_edge(
    db_session: AsyncSession,
) -> None:
    """Never two citations to the same cited paper: two GROBID references that both resolve (via
    dedup) to the same library paper produce a single edge with merged mentions."""
    citing = await make_citing(db_session)
    cited = await add_cited_with_first_author(
        db_session, title="Known library paper", year=2020, first_author="Ann Author"
    )
    d = doc(
        [
            ref("b1", title="Known library paper", authors=["Ann Author"], year=2020),
            ref("b2", title="Known library paper!", authors=["Ann Author"], year=2021),
        ],
        [mention("b1", "First mention."), mention("b2", "Second mention.")],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 1
    assert edges[0].cited_id == cited.id
    assert stats.edges_created == 1 and stats.matched_edges == 1
    sentences = [e["sentence"] for e in context_elements(edges[0].contexts)]
    assert sorted(sentences) == ["First mention.", "Second mention."]
