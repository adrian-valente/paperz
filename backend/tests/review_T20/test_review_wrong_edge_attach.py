"""Review tests (T20): fuzzy-title matching must not attach a GROBID reference's mentions to the
WRONG citation edge.

``title_similarity`` used to be a Dice coefficient over *sets* of normalized word tokens, so it
ignored word order: anagrams scored 1.0. When a paper cites different papers whose titles are
token-anagrams, ``_match_edge_by_title`` sees a tie at 1.0 and —
because it uses ``sim >= best_sim`` — keeps the LAST tied candidate (the docstring claims the first
wins). The mention sentences then land on the wrong edge.

The defect test (``test_anagram_titles_attach_to_the_exact_title_edge``) FAILED against the
original implementation (the mention landed on the edge of the anagrammatic title, inserted
last). The fix (exact normalized-title equality first, unique-best-match on ties, order-aware
sequence-ratio similarity) makes it pass; the companion similarity test was corrected in the fix
round because it asserted the pre-fix order-INsensitive behavior.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SectionKind
from paperz.contracts.parsing import CitationMention, ParsedDocument, ParsedReference, ParsedSection
from paperz.models.papers import Citation, Paper
from paperz.pipeline.references import apply_grobid_references, title_similarity

pytestmark = pytest.mark.db


def test_title_similarity_is_order_aware() -> None:
    # Corrected in the T20 fix round: title_similarity used to be a token-set Dice coefficient
    # (anagrams scored 1.0, which is how mentions could attach to the wrong edge). It is now the
    # order-aware sequence ratio over the normalized titles, so reordered titles score far below
    # the match threshold.
    from paperz.pipeline.references import TITLE_SIMILARITY_THRESHOLD

    assert title_similarity("Effects of A on B", "Effects of B on A") < TITLE_SIMILARITY_THRESHOLD
    assert title_similarity("Dog bites man", "Man bites dog") < TITLE_SIMILARITY_THRESHOLD
    assert title_similarity("Effects of A on B", "Effects of A on B") == 1.0


async def test_anagram_titles_attach_to_the_exact_title_edge(db_session: AsyncSession) -> None:
    citing = Paper(doi="10.5555/t20-citing2", title="The citing paper", year=2024)
    paper_a = Paper(title="Effects of A on B", year=2020)
    paper_b = Paper(title="Effects of B on A", year=2020)
    db_session.add_all([citing, paper_a, paper_b])
    await db_session.flush()
    # edge to A inserted first, edge to B last (select order follows insertion here)
    db_session.add(Citation(citing_id=citing.id, cited_id=paper_a.id, sources=["s2"], contexts={}))
    db_session.add(Citation(citing_id=citing.id, cited_id=paper_b.id, sources=["s2"], contexts={}))
    await db_session.flush()

    doc = ParsedDocument(
        title="Citing",
        sections=[ParsedSection(ordinal=0, kind=SectionKind.ABSTRACT, text="Abstract.")],
        references=[ParsedReference(key="b0", title="Effects of A on B", year=2020)],
        mentions=[
            CitationMention(
                reference_key="b0",
                sentence="We build on the A-on-B result.",
                section_kind=SectionKind.INTRO,
                page=2,
            )
        ],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=doc, depth=0)
    assert stats.matched_edges == 1

    edges = {
        e.cited_id: e
        for e in (
            (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
            .scalars()
            .all()
        )
    }
    edge_a = edges[paper_a.id]
    edge_b = edges[paper_b.id]
    sentences_a = (
        [e["sentence"] for e in (edge_a.contexts or []) if isinstance(e, dict)]
        if isinstance(edge_a.contexts, list)
        else []
    )
    sentences_b = (
        [e["sentence"] for e in (edge_b.contexts or []) if isinstance(e, dict)]
        if isinstance(edge_b.contexts, list)
        else []
    )
    # The reference titled "Effects of A on B" must merge into the edge to paper A — not B.
    assert "We build on the A-on-B result." in sentences_a
    assert "We build on the A-on-B result." not in sentences_b
