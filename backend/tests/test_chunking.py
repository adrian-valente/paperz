"""Tests for the chunker (``paperz.pipeline.chunking``; T20, design §4.2/§6.4 step 4).

Pure tests cover the documented token heuristic, the section-boundary rule, the target/max
packing and the oversized-sentence split; the ``db`` tests cover ``store_chunks`` (replace +
``tsv`` filled by SQL, embeddings NULL). No network, no GROBID.
"""

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SectionKind
from paperz.contracts.parsing import CitationMention, ParsedSection
from paperz.models.analysis import Chunk, PaperSection
from paperz.models.papers import Paper
from paperz.pipeline.chunking import (
    CHUNK_MAX_TOKENS,
    CHUNK_TARGET_TOKENS,
    build_chunks,
    chunk_text,
    estimate_tokens,
    store_chunks,
)

pytestmark = pytest.mark.db


def make_section(
    ordinal: int, text: str, kind: SectionKind = SectionKind.OTHER, **pages: int
) -> ParsedSection:
    return ParsedSection(
        ordinal=ordinal,
        kind=kind,
        heading=f"Section {ordinal}",
        text=text,
        page_from=pages.get("page_from"),
        page_to=pages.get("page_to"),
    )


def sentence(char: str, words: int) -> str:
    """A sentence of ``words`` words starting with ``char`` (so sentences are distinguishable)."""
    return char + " " + " ".join([char * 4] * words) + "."


# --- pure: token heuristic and packing ---------------------------------------------------------


def test_estimate_tokens_uses_4_chars_per_token() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    assert estimate_tokens("x" * 2000) == 500


def test_chunk_text_packs_greedily_up_to_target() -> None:
    # Each sentence is 102 chars -> 26 tokens (ceil(102/4)). Target 500 -> 19 sentences per
    # chunk (19*26 = 494 <= 500, 20*26 = 520 > 500).
    text = " ".join(sentence(chr(ord("A") + i % 26), 20) for i in range(50))
    chunks = chunk_text(text, target_tokens=CHUNK_TARGET_TOKENS, max_tokens=CHUNK_MAX_TOKENS)
    assert len(chunks) == 3  # 19 + 19 + 12
    assert all(estimate_tokens(c) <= CHUNK_TARGET_TOKENS for c in chunks)
    assert " ".join(chunks) == text


def test_chunk_text_never_exceeds_max_tokens() -> None:
    # One huge sentence (no sentence-final punctuation inside) must be hard-split.
    text = " ".join(["word"] * 5000)  # 25k chars -> 6250 tokens > max
    chunks = chunk_text(text, target_tokens=CHUNK_TARGET_TOKENS, max_tokens=CHUNK_MAX_TOKENS)
    assert len(chunks) > 1
    assert all(estimate_tokens(c) <= CHUNK_MAX_TOKENS for c in chunks)
    assert " ".join(chunks) == text


def test_chunk_text_small_text_is_one_chunk() -> None:
    assert chunk_text("One short sentence.") == ["One short sentence."]
    assert chunk_text("") == []
    assert chunk_text("   ") == []


def test_chunk_text_keeps_sentences_whole_when_possible() -> None:
    text = "First sentence here. Second sentence here. Third sentence here."
    chunks = chunk_text(text, target_tokens=5, max_tokens=50)
    assert chunks == ["First sentence here.", "Second sentence here.", "Third sentence here."]


# --- pure: build_chunks respects section boundaries ----------------------------------------------


def test_build_chunks_never_spans_sections() -> None:
    s1 = make_section(0, " ".join(sentence("A", 30) for _ in range(40)), page_from=1, page_to=3)
    s2 = make_section(1, " ".join(sentence("B", 30) for _ in range(40)), page_from=4, page_to=6)
    drafts = build_chunks([s1, s2])
    assert drafts
    for draft in drafts:
        source = s1 if draft.section_ordinal == 0 else s2
        assert draft.text in source.text  # fully contained in one section's text
    # ordinals are global, 0-based and contiguous
    assert [d.ordinal for d in drafts] == list(range(len(drafts)))
    # page ranges come from the section
    assert all(d.page_from == 1 and d.page_to == 3 for d in drafts if d.section_ordinal == 0)
    assert all(d.page_from == 4 and d.page_to == 6 for d in drafts if d.section_ordinal == 1)


def test_build_chunks_refines_pages_with_mentions() -> None:
    s1 = make_section(0, "Alpha one. Beta two. Gamma three.", page_from=1, page_to=9)
    mentions = [
        CitationMention(
            reference_key="b1", sentence="Beta two.", section_kind=SectionKind.OTHER, page=5
        ),
    ]
    drafts = build_chunks([s1], mentions=mentions, target_tokens=8, max_tokens=50)
    # target 8 tokens: "Alpha one." (3 tok) + "Beta two." (3 tok) = 6 <= 8 -> one chunk, then Gamma.
    assert [d.text for d in drafts] == ["Alpha one. Beta two.", "Gamma three."]
    assert drafts[0].page_from == 5 and drafts[0].page_to == 5  # refined by the mention
    assert drafts[1].page_from == 1 and drafts[1].page_to == 9  # section range as fallback


def test_build_chunks_skips_empty_sections() -> None:
    drafts = build_chunks([make_section(0, "   "), make_section(1, "Real text here.")])
    assert len(drafts) == 1
    assert drafts[0].section_ordinal == 1


# --- db: store_chunks replaces and fills tsv ------------------------------------------------------


async def test_store_chunks_replaces_rows_and_fills_tsv(db_session: AsyncSession) -> None:
    paper = Paper(doi="10.5555/t20-chunk", title="Chunking test")
    db_session.add(paper)
    await db_session.flush()
    s1 = PaperSection(
        paper_id=paper.id, ordinal=0, kind=SectionKind.METHODS, text="old", page_from=1, page_to=1
    )
    db_session.add(s1)
    await db_session.flush()
    old = Chunk(paper_id=paper.id, section_id=s1.id, ordinal=0, text="old chunk")
    db_session.add(old)
    await db_session.flush()

    drafts = build_chunks(
        [
            make_section(
                0,
                "RNA sequencing data were deposited under GSE147492. " * 40,
                SectionKind.DATA_AVAILABILITY,
                page_from=2,
                page_to=4,
            )
        ]
    )
    n = await store_chunks(db_session, paper.id, {0: s1.id}, drafts)
    assert n == len(drafts) >= 1

    rows = (
        (
            await db_session.execute(
                select(Chunk).where(Chunk.paper_id == paper.id).order_by(Chunk.ordinal)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == n
    assert all(r.section_id == s1.id for r in rows)
    assert all(r.embedding is None and r.embedding_model is None for r in rows)  # T21a embeds
    assert all(r.tsv is not None for r in rows)
    # tsv is a real english tsvector: it matches a full-text query.
    matched = await db_session.execute(
        select(Chunk.id).where(
            Chunk.paper_id == paper.id,
            Chunk.tsv.op("@@")(text("plainto_tsquery('english', 'sequencing')")),
        )
    )
    assert matched.scalars().all()
    # re-store the same drafts: still exactly n rows (idempotent replace)
    await store_chunks(db_session, paper.id, {0: s1.id}, drafts)
    count = (
        (await db_session.execute(select(Chunk).where(Chunk.paper_id == paper.id))).scalars().all()
    )
    assert len(count) == n
