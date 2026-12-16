"""The library tools of the chat (sprint 7, lane C1), on the test database: every tool's normal
case, bounds and pagination, references vs library papers, the caller's notes and annotations
only, unknown papers, the MCP surface without ``propose_note``, and the evidence pages.

Each test runs inside a transaction rolled back afterwards (the ``session_factory`` fixture gives
the tools the same ``async_sessionmaker`` shape the harness passes in ``ToolContext``).
"""

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.chat.tools import build_tool_registry
from paperz.contracts.chat import (
    PASSAGE_MAX_CHARS,
    READ_SLICE_MAX_CHARS,
    TOOL_RESULT_MAX_CHARS,
    ChatScope,
    ProposalMode,
    ToolContext,
    ToolSurface,
)
from paperz.contracts.domain import ClassificationSource, SectionKind
from paperz.contracts.fakes import FakeLlmClient
from paperz.core.settings import Settings
from paperz.models.analysis import Chunk, PaperSection
from paperz.models.papers import Citation, Paper
from paperz.models.users import UserPaperState
from tests.test_search_support import (
    add_author,
    assign_label,
    classify_citation,
    classify_paper,
    make_annotation,
    make_artifact,
    make_citation_type,
    make_label,
    make_paper,
    make_paper_type,
    make_summary,
    make_user,
    refresh_chunk_tsv,
)

pytestmark = pytest.mark.db


@asynccontextmanager
async def seeded(factory: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    """A session that commits on exit: with ``join_transaction_mode="create_savepoint"`` the
    commit releases the savepoint, so the rows stay visible to the tools' own sessions inside
    the one outer transaction that is rolled back at the end."""
    async with factory() as session:
        yield session
        await session.commit()


@pytest.fixture
async def session_factory(settings: Settings) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A sessionmaker over one connection inside one rolled-back transaction, so the tools'
    own short sessions (from ``ToolContext.sessionmaker``) see the seeded rows."""
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        factory = async_sessionmaker(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )
        try:
            yield factory
        finally:
            await transaction.rollback()
    await engine.dispose()


async def _seed_paper(
    factory: async_sessionmaker[AsyncSession],
    *,
    title: str,
    citation_key: str | None = None,
    in_library: bool = True,
    abstract: str | None = "An abstract about masking.",
) -> Paper:
    async with factory() as session:
        paper = await make_paper(session, title=title, abstract=abstract, in_library=in_library)
        if citation_key is not None:
            paper.citation_key = citation_key
        await session.flush()
        await session.commit()
        return paper


async def _add_section(
    factory: async_sessionmaker[AsyncSession],
    paper: Paper,
    *,
    ordinal: int,
    heading: str,
    number: str | None = None,
    kind: SectionKind = SectionKind.METHODS,
    text: str = "",
    page_from: int | None = 1,
    page_to: int | None = 2,
) -> PaperSection:
    async with factory() as session:
        section = PaperSection(
            id=uuid.uuid4(),
            paper_id=paper.id,
            ordinal=ordinal,
            kind=kind,
            heading=heading,
            number=number,
            text=text,
            page_from=page_from,
            page_to=page_to,
        )
        session.add(section)
        await session.flush()
        await session.commit()
        return section


async def _add_chunk(
    factory: async_sessionmaker[AsyncSession],
    paper: Paper,
    section: PaperSection | None,
    *,
    ordinal: int,
    text: str,
    page_from: int | None,
    page_to: int | None,
) -> Chunk:
    async with factory() as session:
        chunk = Chunk(
            id=uuid.uuid4(),
            paper_id=paper.id,
            section_id=section.id if section else None,
            ordinal=ordinal,
            text=text,
            page_from=page_from,
            page_to=page_to,
        )
        session.add(chunk)
        await session.flush()
        await session.commit()
        return chunk


def _ctx(
    factory: async_sessionmaker[AsyncSession],
    user_id: UUID,
    *,
    scope: ChatScope = ChatScope.LIBRARY,
    scope_paper_id: UUID | None = None,
    surface: ToolSurface = ToolSurface.CHAT,
    llm: FakeLlmClient | None = None,
    propose: Any = None,
) -> ToolContext:
    return ToolContext(
        user_id=user_id,
        scope=scope,
        scope_paper_id=scope_paper_id,
        sessionmaker=factory,
        llm=llm if llm is not None else FakeLlmClient(),
        surface=surface,
        propose=propose,
    )


async def _execute(ctx: ToolContext, name: str, arguments: dict[str, Any]) -> Any:
    registry = build_tool_registry()
    return await registry.execute(ctx, name, json.dumps(arguments))


# --- search_library -----------------------------------------------------------------------------


async def test_search_library_returns_chunk_text_around_the_match_with_evidence(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    bert = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    section = await _add_section(
        session_factory, bert, ordinal=0, heading="Pre-training", number="3", text=""
    )
    long_chunk = (
        "Filler sentence. " * 20
        + "We mask 15% of the input tokens with the [MASK] token. "
        + "More filler. " * 20
    )
    await _add_chunk(
        session_factory, bert, section, ordinal=0, text=long_chunk, page_from=4, page_to=5
    )
    async with seeded(session_factory) as session:
        await refresh_chunk_tsv(session, bert.id)
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "search_library", {"query": "mask tokens"})
    assert result.error is None
    passages = result.content["passages"]
    assert passages
    first = passages[0]
    assert first["citation_key"] == "devlin2019bert"
    assert first["section"] == "Pre-training"
    assert (first["page_from"], first["page_to"]) == (4, 5)
    assert len(first["text"]) <= PASSAGE_MAX_CHARS
    assert "mask 15%" in first["text"], "the window is cut around the match, not the chunk start"
    assert first["text"].endswith("…") or len(long_chunk) <= PASSAGE_MAX_CHARS
    assert result.content["matched_papers"] >= 1
    ev = [e for e in result.evidence if e.kind == "passage"]
    assert ev and ev[0].paper_id == bert.id and (ev[0].page_from, ev[0].page_to) == (4, 5)
    assert result.content["mode_used"] == "hybrid"
    assert "degraded" not in result.content


async def test_search_library_paper_scope_finds_the_paper_in_a_crowded_library(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """B1: in a library where other papers outrank the scope paper library-wide, the paper-scope
    search still returns it (the filter applies before ranking), with up to 15 passages."""
    async with seeded(session_factory) as session:
        user = await make_user(session)
    bert = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    # 12 chunks in the scope paper, each mentioning the query once
    for i in range(12):
        await _add_chunk(
            session_factory,
            bert,
            None,
            ordinal=i,
            text=f"Chunk {i} about masking tokens and ratios.",
            page_from=i + 1,
            page_to=i + 1,
        )
    # 30 other papers, each with many more matching chunks, outranking BERT library-wide
    for j in range(30):
        other = await _seed_paper(session_factory, title=f"Other {j}")
        for i in range(8):
            await _add_chunk(
                session_factory,
                other,
                None,
                ordinal=i,
                text=f"masking tokens masking tokens masking tokens chunk {i} of paper {j}.",
                page_from=1,
                page_to=1,
            )
    async with seeded(session_factory) as session:
        papers = (await session.execute(select(Paper))).scalars().all()
        for paper in papers:
            await refresh_chunk_tsv(session, paper.id)
    ctx = _ctx(session_factory, user.id, scope=ChatScope.PAPER, scope_paper_id=bert.id)
    result = await _execute(ctx, "search_library", {"query": "masking tokens", "limit": 15})
    assert result.error is None
    assert result.content["matched_papers"] == 1
    assert {p["paper_id"] for p in result.content["passages"]} == {str(bert.id)}
    assert len(result.content["passages"]) == 12, "the per-paper cap is lifted for this call"
    assert all(len(p["text"]) <= PASSAGE_MAX_CHARS for p in result.content["passages"])
    # scope="library" from the same conversation searches the whole library
    result = await _execute(
        ctx, "search_library", {"query": "masking tokens", "scope": "library", "limit": 15}
    )
    assert {p["paper_id"] for p in result.content["passages"]} != {str(bert.id)}
    assert result.content["matched_papers"] > 1
    # an explicit paper wins over the scope argument
    other_id = str(
        (
            await _seed_paper(
                session_factory, title="Named paper", abstract="Nothing relevant here."
            )
        ).id
    )
    result = await _execute(
        ctx, "search_library", {"query": "masking", "paper": other_id, "scope": "library"}
    )
    assert result.error is None
    assert result.content["matched_papers"] == 0  # the named paper has no matching chunk
    # a reference cannot be searched in
    ref = await _seed_paper(session_factory, title="A ref", in_library=False)
    result = await _execute(
        ctx, "search_library", {"query": "masking tokens", "paper": str(ref.id)}
    )
    assert result.error is not None and result.error.code == "not_in_library"
    result = await _execute(ctx, "search_library", {"query": "masking tokens", "paper": "nope"})
    assert result.error is not None and result.error.code == "paper_not_found"
    # scope="paper" in a library conversation (no scope paper) is invalid_arguments
    lib_ctx = _ctx(session_factory, user.id)
    result = await _execute(lib_ctx, "search_library", {"query": "masking", "scope": "paper"})
    assert result.error is not None and result.error.code == "invalid_arguments"


async def test_search_library_reports_annotations_only_as_by_you(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """T4: annotation hits keep the team view but never carry another user's name."""
    async with seeded(session_factory) as session:
        user = await make_user(session, name="Ada")
        other = await make_user(session, name="Bob")
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    async with seeded(session_factory) as session:
        artifact = await make_artifact(session, paper)
        await make_annotation(
            session, paper, artifact, other, page=3, quote="masking is done at 15 percent"
        )
        await make_annotation(
            session, paper, artifact, user, page=4, quote="masking ratio of fifteen percent"
        )
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "search_library", {"query": "masking"})
    assert result.error is None
    annotation_hits = [p for p in result.content["passages"] if p["kind"] == "annotation"]
    assert annotation_hits, "the team's annotations are searchable"
    for hit in annotation_hits:
        assert "by_you" in hit and "annotation_author" not in hit
        assert "Bob" not in json.dumps(result.content)
    by_you = {p["by_you"] for p in annotation_hits}
    assert by_you == {True, False}


async def test_search_library_degrades_to_full_text_when_the_embedding_fails(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    bert = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    await _add_chunk(
        session_factory,
        bert,
        None,
        ordinal=0,
        text="We mask 15% of tokens.",
        page_from=4,
        page_to=4,
    )
    async with seeded(session_factory) as session:
        await refresh_chunk_tsv(session, bert.id)
    llm = FakeLlmClient()
    llm.unavailable = 1  # the query embedding raises LlmUnavailable
    ctx = _ctx(session_factory, user.id, llm=llm)
    result = await _execute(ctx, "search_library", {"query": "mask"})
    assert result.error is None
    assert result.content["mode_used"] == "fulltext"
    assert result.content["degraded"]
    assert result.content["passages"]


async def test_get_paper_library_paper_has_analysis_and_counts(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    async with seeded(session_factory) as session:
        await add_author(session, paper, "Devlin")
    async with seeded(session_factory) as session:
        type_row = await make_paper_type(session, "method")
        await classify_paper(session, paper, type_row, source=ClassificationSource.LLM)
        await make_summary(session, paper, type_row, tldr="A deep bidirectional model.")
        label = await make_label(session, "Transformers")
        await assign_label(session, paper, label)
    cited = await _seed_paper(session_factory, title="Cited ref", in_library=False)
    async with seeded(session_factory) as session:
        session.add(Citation(id=uuid.uuid4(), citing_id=paper.id, cited_id=cited.id))
        await session.flush()
    ctx = _ctx(session_factory, user.id)
    for ref in ("devlin2019bert", "@devlin2019bert", str(paper.id)):
        result = await _execute(ctx, "get_paper", {"paper": ref})
        assert result.error is None, ref
        content = result.content
        assert content["paper"]["citation_key"] == "devlin2019bert"
        assert content["paper"]["in_library"] is True
        assert content["paper"]["abstract"]
        assert content["paper"]["authors"] == ["Devlin"]
        assert content["type"]["key"] == "method"
        assert content["tldr"] == "A deep bidirectional model."
        assert content["summary"]
        assert content["labels"] == ["Transformers"]
        assert content["counts"]["references"] == 1
        assert result.evidence[0].kind == "paper" and result.evidence[0].paper_id == paper.id
        assert result.evidence[0].page_from is None


async def test_get_paper_reference_gives_metadata_and_abstract_only(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    await _seed_paper(
        session_factory,
        title="A reference",
        citation_key="vaswani2017",
        in_library=False,
        abstract="Attention is all you need.",
    )
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "get_paper", {"paper": "vaswani2017"})
    assert result.error is None
    content = result.content
    assert content["paper"]["in_library"] is False
    assert content["paper"]["abstract"] == "Attention is all you need."
    for key in ("type", "tldr", "summary", "labels", "counts"):
        assert key not in content
    result = await _execute(ctx, "get_paper", {"paper": "missing"})
    assert result.error is not None and result.error.code == "paper_not_found"


# --- get_outline / read_paper -------------------------------------------------------------------


async def test_get_outline_lists_sections_with_pages(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    await _add_section(
        session_factory,
        paper,
        ordinal=1,
        heading="Introduction",
        number="1",
        kind=SectionKind.INTRO,
        page_from=1,
        page_to=2,
    )
    await _add_section(
        session_factory,
        paper,
        ordinal=2,
        heading="Method",
        number="3",
        page_from=3,
        page_to=6,
    )
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "get_outline", {"paper": "devlin2019bert"})
    assert result.error is None
    sections = result.content["sections"]
    assert [(s["number"], s["heading"], s["page_from"], s["page_to"]) for s in sections] == [
        ("1", "Introduction", 1, 2),
        ("3", "Method", 3, 6),
    ]
    assert {e.kind for e in result.evidence} == {"outline"}
    assert result.evidence[1].page_from == 3 and result.evidence[1].page_to == 6
    ref = await _seed_paper(session_factory, title="ref", in_library=False)
    result = await _execute(ctx, "get_outline", {"paper": str(ref.id)})
    assert result.error is not None and result.error.code == "not_in_library"


async def test_read_paper_sections_pages_and_slice_evidence(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """B2 + T1: slices reassemble the full text, each slice's evidence covers only its own
    pages, and section matching is number -> heading -> ordinal."""
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    await _add_section(
        session_factory,
        paper,
        ordinal=0,
        heading="Abstract",
        number=None,
        kind=SectionKind.ABSTRACT,
        text="",
        page_from=1,
        page_to=1,
    )
    await _add_section(
        session_factory,
        paper,
        ordinal=1,
        heading="Introduction",
        number="1",
        text="",
        page_from=1,
        page_to=1,
    )
    await _add_section(
        session_factory,
        paper,
        ordinal=2,
        heading="Background",
        number="2",
        text="",
        page_from=2,
        page_to=2,
    )
    await _add_section(
        session_factory,
        paper,
        ordinal=3,
        heading="Transformers",
        number="2.1",
        text="",
        page_from=11,
        page_to=11,
    )
    method = await _add_section(
        session_factory,
        paper,
        ordinal=4,
        heading="Method",
        number="3",
        text="",
        page_from=2,
        page_to=10,
    )
    # 10 chunks of 1000 chars each, one per page 1..10
    texts = []
    for i in range(10):
        text = (f"page {i + 1} " + ("word " * 190)).ljust(1000)
        texts.append(text)
        await _add_chunk(
            session_factory,
            paper,
            method if i < 9 else None,
            ordinal=i,
            text=text,
            page_from=i + 1,
            page_to=i + 1,
        )
    ctx = _ctx(session_factory, user.id, scope=ChatScope.PAPER, scope_paper_id=paper.id)

    # T1: "3" matches the section NUMBERED 3 (Method, ordinal 4), not the ordinal-3 section
    # (Transformers "2.1") — number first, then heading, then ordinal. Fails with an
    # ordinal-first matcher.
    by_number = await _execute(ctx, "read_paper", {"section": "3"})
    assert by_number.error is None
    assert by_number.content["section"]["heading"] == "Method"
    assert by_number.content["section"]["ordinal"] == 4
    # heading, case-insensitive
    by_heading = await _execute(ctx, "read_paper", {"section": "transformers"})
    assert by_heading.content["section"]["heading"] == "Transformers"
    # 0-based ordinal: "0" matches no number/heading, so the ordinal-0 section
    by_ordinal = await _execute(ctx, "read_paper", {"section": "0"})
    assert by_ordinal.content["section"]["ordinal"] == 0
    # omitted paper defaults to the scope paper
    omitted = await _execute(ctx, "read_paper", {"pages": "1-1"})
    assert omitted.error is None and omitted.content["paper"]["id"] == str(paper.id)

    # B2: whole-paper read in slices; slice1 + slice2 == the full text; each slice's evidence
    # covers only its own pages
    full_text = "\n\n".join(texts)
    slice1 = await _execute(ctx, "read_paper", {})
    assert slice1.error is None
    assert slice1.content["next_cursor"] == READ_SLICE_MAX_CHARS
    assert len(slice1.content["text"]) == READ_SLICE_MAX_CHARS
    assert (slice1.evidence[0].page_from, slice1.evidence[0].page_to) == (1, 8), (
        "slice 1 covers only the pages of the chunks it returns"
    )
    slice2 = await _execute(ctx, "read_paper", {"cursor": READ_SLICE_MAX_CHARS})
    assert slice2.content["text"]
    assert slice2.content["next_cursor"] is None
    assert slice1.content["text"] + slice2.content["text"] == full_text
    assert (slice2.evidence[0].page_from, slice2.evidence[0].page_to) == (8, 10)

    # pages read: evidence pages come from the covered chunks, never the requested bounds
    by_pages = await _execute(ctx, "read_paper", {"pages": "4-100"})  # paper has 10 pages
    assert by_pages.error is None
    assert by_pages.content["pages"] == {"from": 4, "to": 10}, "never inflated to the requested end"
    assert "page 4" in by_pages.content["text"]

    both = await _execute(ctx, "read_paper", {"section": "3", "pages": "2-3"})
    assert both.error is not None and both.error.code == "invalid_arguments"
    bad_section = await _execute(ctx, "read_paper", {"section": "9"})
    assert bad_section.error is not None and bad_section.error.code == "section_not_found"
    assert "Method" in (bad_section.error.hint or "")
    out_of_range = await _execute(ctx, "read_paper", {"pages": "40-50"})
    assert out_of_range.error is not None and out_of_range.error.code == "section_out_of_range"
    bad_pages = await _execute(ctx, "read_paper", {"pages": "x-y"})
    assert bad_pages.error is not None and bad_pages.error.code == "invalid_arguments"
    ref = await _seed_paper(session_factory, title="ref", in_library=False)
    not_lib = await _execute(ctx, "read_paper", {"paper": str(ref.id)})
    assert not_lib.error is not None and not_lib.error.code == "not_in_library"
    # omitted paper in a library conversation is invalid_arguments (T2)
    lib_ctx = _ctx(session_factory, user.id)
    missing = await _execute(lib_ctx, "read_paper", {"pages": "1-2"})
    assert missing.error is not None and missing.error.code == "invalid_arguments"


async def _seed_edges(
    session_factory: async_sessionmaker[AsyncSession],
    paper: Paper,
) -> tuple[Paper, Paper, Citation]:
    """A linked library cited paper, a linked reference, and a raw (unresolved) edge."""
    cited_lib = await _seed_paper(session_factory, title="Cited lib", citation_key="citedlib2020")
    cited_ref = await _seed_paper(session_factory, title="Cited ref", in_library=False)
    async with seeded(session_factory) as session:
        ctype = await make_citation_type(session, "uses_method")
        edge1 = Citation(
            id=uuid.uuid4(),
            citing_id=paper.id,
            cited_id=cited_lib.id,
            contexts=[{"sentence": "As shown before.", "page": 4, "source": "grobid"}],
        )
        edge2 = Citation(id=uuid.uuid4(), citing_id=paper.id, cited_id=cited_ref.id)
        edge3 = Citation(
            id=uuid.uuid4(),
            citing_id=paper.id,
            cited_id=None,
            raw_reference="A. Author, Some title, Nature 2019.",
            raw_title="Some title",
            raw_year=2019,
            raw_authors="A. Author",
            raw_venue="Nature",
        )
        for edge in (edge1, edge2, edge3):
            session.add(edge)
        await session.flush()
        await classify_citation(session, edge1, ctype, source=ClassificationSource.LLM)
        await session.flush()
    return cited_lib, cited_ref, edge1


async def test_get_references_lists_edges_types_sentences_and_raw(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    cited_lib, _cited_ref, _edge1 = await _seed_edges(session_factory, paper)
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "get_references", {"paper": "devlin2019bert"})
    assert result.error is None
    items = result.content["references"]
    assert len(items) == 3
    linked = next(i for i in items if i["cited"] and i["cited"]["citation_key"] == "citedlib2020")
    assert linked["types"] == ["uses_method"]
    assert linked["sentences"] == [{"sentence": "As shown before.", "page": 4}]
    raw = next(i for i in items if i["cited"] is None)
    assert raw["raw"]["title"] == "Some title"
    assert raw["raw"]["year"] == 2019
    kinds = {e.kind for e in result.evidence}
    assert "paper" in kinds and "references" in kinds
    ref_ev = next(e for e in result.evidence if e.kind == "references")
    assert (ref_ev.page_from, ref_ev.page_to) == (4, 4) and ref_ev.paper_id == paper.id
    # type filter
    filtered = await _execute(
        ctx, "get_references", {"paper": "devlin2019bert", "type": "uses_method"}
    )
    assert len(filtered.content["references"]) == 1
    other = await _execute(ctx, "get_references", {"paper": "devlin2019bert", "type": "background"})
    assert other.content["references"] == []
    assert cited_lib is not None


async def test_get_references_paginates_by_budget_with_a_truthful_cursor(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """B3: a page fills up to the character budget and next_cursor = offset + len(items), so
    no edge is skipped; the evidence covers only the kept edges."""
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    big = "A very long raw reference string. " * 120  # ~4.4k chars per edge
    async with seeded(session_factory) as session:
        for i in range(25):
            session.add(
                Citation(
                    id=uuid.uuid4(),
                    citing_id=paper.id,
                    cited_id=None,
                    raw_reference=big + f"(ref {i})",
                    raw_title=f"Ref {i}",
                )
            )
        await session.flush()
    ctx = _ctx(session_factory, user.id)
    page1 = await _execute(ctx, "get_references", {"paper": "devlin2019bert"})
    assert page1.error is None
    items1 = page1.content["references"]
    assert 0 < len(items1) < 25, "the budget cut the page"
    assert page1.content["next_cursor"] == str(len(items1))
    assert len(json.dumps(page1.content, ensure_ascii=False)) <= TOOL_RESULT_MAX_CHARS
    page2 = await _execute(
        ctx,
        "get_references",
        {"paper": "devlin2019bert", "cursor": int(page1.content["next_cursor"])},
    )
    items2 = page2.content["references"]
    assert items2 and items2[0]["raw"]["title"] != items1[-1]["raw"]["title"], "no edge skipped"
    titles = {i["raw"]["title"] for i in items1} | {i["raw"]["title"] for i in items2}
    assert len(titles) == len(items1) + len(items2)
    # evidence covers only kept items (one raw edge has no paper evidence, so check counts via
    # a linked variant below)
    # T5: the type filter uses the effective types (a human row wins over the llm row)
    async with seeded(session_factory) as session:
        ctype_llm = await make_citation_type(session, "uses_method")
        ctype_human = await make_citation_type(session, "background")
        edge = Citation(id=uuid.uuid4(), citing_id=paper.id, cited_id=None, raw_reference="x")
        session.add(edge)
        await session.flush()
        await classify_citation(session, edge, ctype_llm, source=ClassificationSource.LLM)
        await classify_citation(session, edge, ctype_human, source=ClassificationSource.HUMAN)
        await session.flush()
    filtered = await _execute(
        ctx, "get_references", {"paper": "devlin2019bert", "type": "uses_method"}
    )
    assert all("uses_method" not in i["types"] for i in filtered.content["references"])
    assert any(i["types"] == ["background"] for i in filtered.content["references"])
    kept = await _execute(ctx, "get_references", {"paper": "devlin2019bert", "type": "background"})
    assert any(i["types"] == ["background"] for i in kept.content["references"])


async def test_get_citing_lists_library_citers_only(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    target = await _seed_paper(session_factory, title="Target", citation_key="target2021")
    citer_lib = await _seed_paper(session_factory, title="Lib citer", citation_key="citer2022")
    citer_ref = await _seed_paper(session_factory, title="Ref citer", in_library=False)
    async with seeded(session_factory) as session:
        ctype = await make_citation_type(session, "builds_on")
        edge = Citation(
            id=uuid.uuid4(),
            citing_id=citer_lib.id,
            cited_id=target.id,
            contexts=[{"sentence": "We build on it.", "page": 7, "source": "grobid"}],
        )
        session.add(edge)
        session.add(Citation(id=uuid.uuid4(), citing_id=citer_ref.id, cited_id=target.id))
        await session.flush()
        await classify_citation(session, edge, ctype, source=ClassificationSource.HUMAN)
        await session.flush()
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "get_citing", {"paper": "target2021"})
    assert result.error is None
    items = result.content["citing"]
    assert len(items) == 1  # the reference citer is never listed
    assert items[0]["citing"]["citation_key"] == "citer2022"
    assert items[0]["cited"]["citation_key"] == "target2021"
    assert items[0]["types"] == ["builds_on"]
    assert items[0]["sentences"] == [{"sentence": "We build on it.", "page": 7}]
    kinds = {e.kind for e in result.evidence}
    assert kinds == {"paper", "citing"}


# --- notes and annotations ----------------------------------------------------------------------


async def test_get_my_notes_returns_only_the_callers_note(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session, name="Ada")
        other = await make_user(session, name="Bob")
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    async with seeded(session_factory) as session:
        session.add(UserPaperState(user_id=other.id, paper_id=paper.id, note_md="Bob's note"))
        session.add(UserPaperState(user_id=user.id, paper_id=paper.id, note_md="My note"))
        await session.flush()
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "get_my_notes", {"paper": "devlin2019bert"})
    assert result.error is None
    assert result.content["note_md"] == "My note"
    assert result.evidence[0].kind == "notes"
    other_ctx = _ctx(session_factory, other.id)
    other_result = await _execute(other_ctx, "get_my_notes", {"paper": "devlin2019bert"})
    assert other_result.content["note_md"] == "Bob's note"
    async with seeded(session_factory) as session:
        third_user = await make_user(session, name="Cleo")
    third = await _execute(
        _ctx(session_factory, third_user.id), "get_my_notes", {"paper": "devlin2019bert"}
    )
    assert third.content["note_md"] is None


async def test_get_my_annotations_returns_only_the_callers(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session, name="Ada")
        other = await make_user(session, name="Bob")
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    async with seeded(session_factory) as session:
        artifact = await make_artifact(session, paper)
        await make_annotation(
            session, paper, artifact, user, page=3, quote="multi-head", note_md="key"
        )
        await make_annotation(session, paper, artifact, other, page=5, quote="Bob's quote")
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "get_my_annotations", {"paper": "devlin2019bert"})
    assert result.error is None
    items = result.content["annotations"]
    assert len(items) == 1 and items[0]["quote"] == "multi-head" and items[0]["page"] == 3
    assert items[0]["note_md"] == "key"
    assert result.evidence[0].kind == "annotations" and result.evidence[0].page_from == 3


# --- propose_note ---------------------------------------------------------------------------------


async def test_propose_note_creates_a_pending_proposal(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    proposals: list[tuple[UUID, ProposalMode, str]] = []

    async def propose(paper_id: UUID, mode: ProposalMode, text: str) -> UUID:
        proposals.append((paper_id, mode, text))
        return uuid.uuid4()

    ctx = _ctx(session_factory, user.id, propose=propose)
    result = await _execute(
        ctx,
        "propose_note",
        {"paper": "devlin2019bert", "text": "Masking ratio: 15%.", "mode": "append"},
    )
    assert result.error is None
    assert result.content["status"] == "awaiting_user_confirmation"
    assert result.proposal_id is not None
    assert str(result.proposal_id) == result.content["proposal_id"]
    assert proposals == [(paper.id, ProposalMode.APPEND, "Masking ratio: 15%.")]
    assert result.evidence[0].kind == "paper"

    ref = await _seed_paper(session_factory, title="ref", in_library=False)
    bad = await _execute(ctx, "propose_note", {"paper": str(ref.id), "text": "x"})
    assert bad.error is not None and bad.error.code == "not_in_library"
    no_propose = _ctx(session_factory, user.id, propose=None)
    unavailable = await _execute(
        no_propose, "propose_note", {"paper": "devlin2019bert", "text": "x"}
    )
    assert unavailable.error is not None and unavailable.error.code == "not_available"
    # Over MCP the tool is not offered at all.
    mcp_ctx = _ctx(session_factory, user.id, surface=ToolSurface.MCP, propose=propose)
    mcp = await _execute(mcp_ctx, "propose_note", {"paper": "devlin2019bert", "text": "x"})
    assert mcp.error is not None and mcp.error.code == "unknown_tool"
    # And the MCP surface still serves the read tools.
    ok = await _execute(mcp_ctx, "get_paper", {"paper": "devlin2019bert"})
    assert ok.error is None


async def test_registry_describe_gives_the_activity_line(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    registry = build_tool_registry()
    assert registry.describe("search_library", '{"query": "masking ratio"}') == (
        "Searched your library for 'masking ratio'"
    )
    assert registry.describe("read_paper", '{"paper": "devlin2019bert", "pages": "4-6"}') == (
        "Read devlin2019bert pp. 4-6"
    )
    assert registry.describe("get_paper", "nope") == "Called get_paper"
    ctx = _ctx(session_factory, user.id)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    result = await registry.execute(ctx, "get_paper", json.dumps({"paper": str(paper.id)}))
    assert result.error is None and result.content["paper"]["citation_key"] == "devlin2019bert"


async def test_paper_argument_defaults_and_ambiguity(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """T2 + T7: an omitted paper defaults to the scope paper; two keys differing only in case are
    an ambiguous_paper error listing the candidates, never a random pick."""
    async with seeded(session_factory) as session:
        user = await make_user(session)
    low = await _seed_paper(session_factory, title="Low", citation_key="devlin2019bert")
    up = await _seed_paper(session_factory, title="Up", citation_key="Devlin2019Bert")
    paper_ctx = _ctx(session_factory, user.id, scope=ChatScope.PAPER, scope_paper_id=low.id)
    result = await _execute(paper_ctx, "get_paper", {})
    assert result.error is None and result.content["paper"]["id"] == str(low.id)
    result = await _execute(paper_ctx, "get_outline", {})
    assert result.error is None
    lib_ctx = _ctx(session_factory, user.id)
    missing = await _execute(lib_ctx, "get_paper", {})
    assert missing.error is not None and missing.error.code == "invalid_arguments"
    ambiguous = await _execute(lib_ctx, "get_paper", {"paper": "DEVLIN2019BERT"})
    assert ambiguous.error is not None and ambiguous.error.code == "ambiguous_paper"
    assert (
        "devlin2019bert" in ambiguous.error.message and "Devlin2019Bert" in ambiguous.error.message
    )
    exact = await _execute(lib_ctx, "get_paper", {"paper": "Devlin2019Bert"})
    assert exact.error is None and exact.content["paper"]["id"] == str(up.id)


async def test_get_my_notes_paginates_with_a_cursor(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """T6: a long note is read in slices via next_cursor."""
    async with seeded(session_factory) as session:
        user = await make_user(session, name="Ada")
        other = await make_user(session, name="Bob")
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    long_note = "note word. " * 2000  # 10k chars > READ_SLICE_MAX_CHARS
    async with seeded(session_factory) as session:
        session.add(UserPaperState(user_id=user.id, paper_id=paper.id, note_md=long_note))
        session.add(UserPaperState(user_id=other.id, paper_id=paper.id, note_md="Bob's note"))
        await session.flush()
    ctx = _ctx(session_factory, user.id)
    first = await _execute(ctx, "get_my_notes", {"paper": "devlin2019bert"})
    assert first.error is None
    assert len(first.content["note_md"]) == READ_SLICE_MAX_CHARS
    assert first.content["next_cursor"] == str(READ_SLICE_MAX_CHARS)
    assert first.content["total_chars"] == len(long_note)
    parts = [first.content["note_md"]]
    cursor = first.content["next_cursor"]
    while cursor is not None:
        page = await _execute(
            ctx, "get_my_notes", {"paper": "devlin2019bert", "cursor": int(cursor)}
        )
        parts.append(page.content["note_md"])
        cursor = page.content["next_cursor"]
    assert "".join(parts) == long_note
    other_ctx = _ctx(session_factory, other.id)
    assert (await _execute(other_ctx, "get_my_notes", {"paper": "devlin2019bert"})).content[
        "note_md"
    ] == "Bob's note"


async def test_get_my_annotations_paginate_with_a_cursor(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """T6: annotations page by cursor; only the caller's are returned."""
    async with seeded(session_factory) as session:
        user = await make_user(session, name="Ada")
        other = await make_user(session, name="Bob")
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    async with seeded(session_factory) as session:
        artifact = await make_artifact(session, paper)
        for i in range(6):
            await make_annotation(
                session,
                paper,
                artifact,
                user,
                page=i + 1,
                quote="x" * 3000,
                note_md="n" * 3000,
            )
        await make_annotation(session, paper, artifact, other, page=9, quote="Bob's")
        await session.flush()
    ctx = _ctx(session_factory, user.id)
    page1 = await _execute(ctx, "get_my_annotations", {"paper": "devlin2019bert"})
    assert page1.error is None
    items1 = page1.content["annotations"]
    assert 0 < len(items1) < 6, "the budget cut the page"
    assert page1.content["next_cursor"] == str(len(items1))
    assert len(json.dumps(page1.content, ensure_ascii=False)) <= TOOL_RESULT_MAX_CHARS
    assert all(i["page"] != 9 for i in items1)
    assert len(page1.evidence) == len(items1)
    all_items = list(items1)
    cursor = page1.content["next_cursor"]
    while cursor is not None:
        page = await _execute(
            ctx, "get_my_annotations", {"paper": "devlin2019bert", "cursor": int(cursor)}
        )
        all_items.extend(page.content["annotations"])
        cursor = page.content["next_cursor"]
    assert len(all_items) == 6
    assert {i["page"] for i in all_items} == {1, 2, 3, 4, 5, 6}


async def test_get_references_evidence_covers_only_the_kept_edges(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """B3: each kept edge contributes its evidence (cited paper + sentence pages); a cut page
    does not verify the edges it dropped."""
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    async with seeded(session_factory) as session:
        for i in range(10):
            cited = await make_paper(session, title=f"Cited {i}")
            cited.citation_key = f"cited{i}"
            await session.flush()
            session.add(
                Citation(
                    id=uuid.uuid4(),
                    citing_id=paper.id,
                    cited_id=cited.id,
                    contexts=[{"sentence": "s" * 3000, "page": i + 1, "source": "grobid"}],
                )
            )
        await session.flush()
    ctx = _ctx(session_factory, user.id)
    page1 = await _execute(ctx, "get_references", {"paper": "devlin2019bert"})
    items1 = page1.content["references"]
    assert 0 < len(items1) < 10
    cited_keys = {i["cited"]["citation_key"] for i in items1}
    paper_ev = [e for e in page1.evidence if e.kind == "paper"]
    ref_ev = [e for e in page1.evidence if e.kind == "references"]
    assert {e.citation_key for e in paper_ev} == cited_keys
    assert len(ref_ev) == len(items1)  # one sentence page each
    assert all(e.page_from is not None for e in ref_ev)


async def test_search_library_fits_its_own_passage_budget_with_evidence_per_kept_passage(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """N1(a): with limit=15 and 700-char passages, the tool keeps fewer whole passages (with a
    count and a hint) instead of letting the registry shrink them; the evidence matches the
    kept passages exactly."""
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    for i in range(15):
        await _add_chunk(
            session_factory,
            paper,
            None,
            ordinal=i,
            text=("word " * 170) + f"masking tokens unique{i}.",
            page_from=i + 1,
            page_to=i + 1,
        )
    async with seeded(session_factory) as session:
        await refresh_chunk_tsv(session, paper.id)
    ctx = _ctx(session_factory, user.id, scope=ChatScope.PAPER, scope_paper_id=paper.id)
    result = await _execute(ctx, "search_library", {"query": "masking tokens", "limit": 15})
    assert result.error is None
    passages = result.content["passages"]
    assert len(passages) < 15, "the tool kept fewer whole passages"
    assert result.content["passages_omitted"] == 15 - len(passages)
    assert "hint" in result.content
    assert len(json.dumps(result.content, ensure_ascii=False)) <= TOOL_RESULT_MAX_CHARS
    assert all(len(p["text"]) <= PASSAGE_MAX_CHARS for p in passages)
    assert not any(p["text"].endswith("…[truncated]") for p in passages), "no passage was mangled"
    assert len(result.evidence) == len(passages), "one evidence per kept passage"
    assert {e.item_index for e in result.evidence} == set(range(len(passages)))
    assert result.content["matched_passages"] >= 15, "the count covers what was matched (N4)"


async def test_get_outline_fits_its_own_section_budget(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """N1(a): 200 sections do not get mangled or replaced by a notice; the tool keeps the
    sections that fit, with a count and a hint, and trims the evidence to them."""
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    for i in range(200):
        await _add_section(
            session_factory,
            paper,
            ordinal=i,
            heading=f"Section {i} " + "x" * 40,
            number=str(i + 1),
            text="",
            page_from=i + 1,
            page_to=i + 1,
        )
    ctx = _ctx(session_factory, user.id, scope=ChatScope.PAPER, scope_paper_id=paper.id)
    result = await _execute(ctx, "get_outline", {})
    assert result.error is None
    sections = result.content["sections"]
    assert 0 < len(sections) < 200
    assert result.content["sections_omitted"] == 200 - len(sections)
    assert "hint" in result.content
    assert len(json.dumps(result.content, ensure_ascii=False)) <= TOOL_RESULT_MAX_CHARS
    assert all(s["heading"].startswith("Section ") for s in sections), "no heading mangled"
    assert len(result.evidence) == len(sections)
    assert {e.item_index for e in result.evidence} == set(range(len(sections)))


async def test_get_paper_caps_the_author_list(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """N1(b): 1500 authors come back as the first 20 plus a count, not as a shrunken list."""
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(
        session_factory, title="A title that stays whole", citation_key="devlin2019bert"
    )
    async with seeded(session_factory) as session:
        for i in range(1500):
            await add_author(session, paper, f"Author {i}", position=i)
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "get_paper", {"paper": "devlin2019bert"})
    assert result.error is None
    assert result.content["paper"]["authors"] == [f"Author {i}" for i in range(20)]
    assert result.content["paper"]["authors_omitted"] == 1480
    assert result.content["paper"]["title"] == "A title that stays whole"
    assert len(json.dumps(result.content, ensure_ascii=False)) <= TOOL_RESULT_MAX_CHARS


async def test_passage_window_keeps_the_match_when_no_sentence_boundary_is_near(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """N3: the window does not snap back to a ". " 1500 chars before the match."""
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    long_no_periods = "z" * 1500
    await _add_chunk(
        session_factory,
        paper,
        None,
        ordinal=0,
        text=long_no_periods + " The masking ratio is 15 percent. " + "z" * 100,
        page_from=4,
        page_to=4,
    )
    async with seeded(session_factory) as session:
        await refresh_chunk_tsv(session, paper.id)
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "search_library", {"query": "masking ratio"})
    assert result.error is None
    assert result.content["passages"]
    assert "masking ratio is 15 percent" in result.content["passages"][0]["text"], (
        "the window still contains the match"
    )


async def test_empty_paper_argument_is_paper_not_found(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """T2 nit: paper="" is paper_not_found, not 'missing' (it must not default to the scope
    paper)."""
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    ctx = _ctx(session_factory, user.id, scope=ChatScope.PAPER, scope_paper_id=paper.id)
    result = await _execute(ctx, "get_paper", {"paper": ""})
    assert result.error is not None and result.error.code == "paper_not_found"


async def test_search_library_separates_limit_overflow_from_size_omission(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Item 1: a default search (limit=8) that fits easily reports `more_matches` with the
    raise-limit advice, not the size hint; the size hint appears only when the budget cut."""
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    for i in range(12):
        await _add_chunk(
            session_factory,
            paper,
            None,
            ordinal=i,
            text=f"small masking chunk {i}.",
            page_from=i + 1,
            page_to=i + 1,
        )
    async with seeded(session_factory) as session:
        await refresh_chunk_tsv(session, paper.id)
    ctx = _ctx(session_factory, user.id, scope=ChatScope.PAPER, scope_paper_id=paper.id)
    result = await _execute(ctx, "search_library", {"query": "masking"})  # default limit=8
    assert result.error is None
    assert len(result.content["passages"]) == 8
    assert result.content["more_matches"] == 4
    assert "raise `limit`" in result.content["limit_hint"]
    assert "passages_omitted" not in result.content, "no size hint when the budget did not cut"
    assert "hint" not in result.content
