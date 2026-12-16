"""Tests for the ``get_figures`` chat tool (sprint 7, lane F1), on the test database, in the
shape of ``tests.test_chat_tools_library.py``: the normal case with evidence, the paper
argument's defaults, references vs library papers, the empty case, the caption cap and the
list's own character budget (whole items only, ``figures_omitted`` + hint, evidence per kept
item), and both surfaces (chat and MCP) with a flat schema.

Each test runs inside a transaction rolled back afterwards (the ``session_factory`` fixture
gives the tools the same ``async_sessionmaker`` shape the harness passes in ``ToolContext``).
"""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.chat.tools import build_tool_registry
from paperz.contracts.chat import (
    TOOL_RESULT_MAX_CHARS,
    ChatScope,
    ToolContext,
    ToolSurface,
)
from paperz.contracts.fakes import FakeLlmClient
from paperz.core.settings import Settings
from paperz.models.figures import PaperFigure
from paperz.models.papers import Paper
from tests.test_search_support import make_paper, make_user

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


def _ctx(
    factory: async_sessionmaker[AsyncSession],
    user_id: UUID,
    *,
    scope: ChatScope = ChatScope.LIBRARY,
    scope_paper_id: UUID | None = None,
    surface: ToolSurface = ToolSurface.CHAT,
) -> ToolContext:
    return ToolContext(
        user_id=user_id,
        scope=scope,
        scope_paper_id=scope_paper_id,
        sessionmaker=factory,
        llm=FakeLlmClient(),
        surface=surface,
    )


async def _execute(ctx: ToolContext, name: str, arguments: dict[str, Any]) -> Any:
    registry = build_tool_registry()
    return await registry.execute(ctx, name, json.dumps(arguments))


async def _seed_paper(
    factory: async_sessionmaker[AsyncSession],
    *,
    title: str,
    citation_key: str | None = None,
    in_library: bool = True,
) -> Paper:
    async with seeded(factory) as session:
        paper = await make_paper(session, title=title, in_library=in_library)
        if citation_key is not None:
            paper.citation_key = citation_key
        await session.flush()
        await session.commit()
        return paper


async def _add_figures(
    factory: async_sessionmaker[AsyncSession],
    paper: Paper,
    figures: list[dict[str, Any]],
) -> None:
    async with seeded(factory) as session:
        for item in figures:
            session.add(PaperFigure(paper_id=paper.id, **item))
        await session.commit()


async def test_get_figures_returns_figures_tables_pages_and_evidence(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    await _add_figures(
        session_factory,
        paper,
        [
            {
                "ordinal": 0,
                "kind": "figure",
                "label": "1",
                "caption": "Figure 1: Overall pre-training and fine-tuning procedures.",
                "page": 3,
            },
            {
                "ordinal": 1,
                "kind": "table",
                "label": "8",
                "caption": "Ablation over different masking strategies.",
                "page": 16,
            },
            {"ordinal": 2, "kind": "figure", "label": "2", "caption": None, "page": None},
        ],
    )
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "get_figures", {"paper": "devlin2019bert"})
    assert result.error is None
    content = result.content
    assert content["paper"]["citation_key"] == "devlin2019bert"
    assert content["total"] == 3
    figures = content["figures"]
    assert [f["ordinal"] for f in figures] == [0, 1, 2]
    assert [f["kind"] for f in figures] == ["figure", "table", "figure"]
    assert [f["label"] for f in figures] == ["1", "8", "2"]
    assert figures[0]["caption"].startswith("Figure 1: Overall")
    assert figures[0]["page"] == 3 and figures[1]["page"] == 16 and figures[2]["page"] is None
    assert "figures_omitted" not in content
    # evidence: one kind="figures" entry per item, with the item's page and item_index
    assert len(result.evidence) == 3
    assert all(e.kind == "figures" and e.paper_id == paper.id for e in result.evidence)
    assert [(e.item_index, e.page_from, e.page_to) for e in result.evidence] == [
        (0, 3, 3),
        (1, 16, 16),
        (2, None, None),
    ]
    assert "3" in result.summary


async def test_get_figures_defaults_to_the_scope_paper_in_a_paper_chat(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    await _add_figures(
        session_factory,
        paper,
        [{"ordinal": 0, "kind": "table", "label": "1", "caption": "A caption.", "page": 6}],
    )
    ctx = _ctx(session_factory, user.id, scope=ChatScope.PAPER, scope_paper_id=paper.id)
    result = await _execute(ctx, "get_figures", {})  # no paper argument
    assert result.error is None
    assert len(result.content["figures"]) == 1
    assert result.content["figures"][0]["kind"] == "table"
    # an explicit paper wins over the scope
    other = await _seed_paper(session_factory, title="Other", citation_key="other2024")
    await _add_figures(
        session_factory,
        other,
        [{"ordinal": 0, "kind": "figure", "label": "9", "caption": "Other figure.", "page": 2}],
    )
    result = await _execute(ctx, "get_figures", {"paper": "other2024"})
    assert result.error is None
    assert result.content["figures"][0]["label"] == "9"
    # in a library chat an omitted paper is an error, not a default
    lib_ctx = _ctx(session_factory, user.id, scope=ChatScope.LIBRARY)
    result = await _execute(lib_ctx, "get_figures", {})
    assert result.error is not None and result.error.code == "invalid_arguments"


async def test_get_figures_reference_is_not_in_library(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    await _seed_paper(
        session_factory, title="A reference", citation_key="cited2020", in_library=False
    )
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "get_figures", {"paper": "cited2020"})
    assert result.error is not None and result.error.code == "not_in_library"
    assert "reference" in result.error.message


async def test_get_figures_library_paper_without_figures_gives_empty_list_and_hint(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    ctx = _ctx(session_factory, user.id, scope=ChatScope.PAPER, scope_paper_id=paper.id)
    result = await _execute(ctx, "get_figures", {})
    assert result.error is None
    assert result.content["figures"] == []
    assert result.content["total"] == 0
    assert "no figures" in result.content["hint"] and "not be parsed yet" in result.content["hint"]
    assert result.evidence == []


async def test_get_figures_caps_long_captions_and_marks_truncated(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    long_caption = "word " * 200  # 1000 characters
    await _add_figures(
        session_factory,
        paper,
        [
            {"ordinal": 0, "kind": "figure", "label": "1", "caption": long_caption, "page": 3},
            {"ordinal": 1, "kind": "figure", "label": "2", "caption": "short.", "page": 5},
        ],
    )
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "get_figures", {"paper": "devlin2019bert"})
    assert result.error is None
    figures = result.content["figures"]
    assert len(figures) == 2
    capped = figures[0]["caption"]
    assert len(capped) <= 601 and capped.endswith("…")
    assert figures[0]["truncated"] is True
    assert figures[1]["caption"] == "short." and "truncated" not in figures[1]
    assert len(json.dumps(result.content, ensure_ascii=False)) <= TOOL_RESULT_MAX_CHARS


async def test_get_figures_fits_its_own_budget_and_pages_with_offset(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """200 figures: the tool keeps whole items that fit its own character budget, reports
    ``figures_omitted`` with an ``offset=`` hint and a ``next_offset``, and the evidence is
    0-based within the returned page — so the registry's shrinker never has to cut the list
    (``truncated`` stays False, no item is mangled). A second call with ``offset=next_offset``
    returns the rest, with the absolute ordinals."""
    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    n = 200
    await _add_figures(
        session_factory,
        paper,
        [
            {
                "ordinal": i,
                "kind": "table" if i % 2 else "figure",
                "label": str(i + 1),
                "caption": f"Caption number {i} with some words to give the item a realistic size.",
                "page": i + 1,
            }
            for i in range(n)
        ],
    )
    ctx = _ctx(session_factory, user.id, scope=ChatScope.PAPER, scope_paper_id=paper.id)
    result = await _execute(ctx, "get_figures", {})
    assert result.error is None
    assert result.truncated is False, "the tool fit its own budget; the registry did not shrink"
    content = result.content
    figures = content["figures"]
    assert 0 < len(figures) < n
    assert content["total"] == n and content["offset"] == 0
    assert content["figures_omitted"] == n - len(figures)
    assert content["next_offset"] == len(figures)
    assert f"offset={len(figures)}" in content["hint"]
    assert len(json.dumps(content, ensure_ascii=False)) <= TOOL_RESULT_MAX_CHARS
    assert all(f["caption"].startswith("Caption number") for f in figures), "no item mangled"
    # evidence: one per kept item, item_index 0-based within the returned page
    assert len(result.evidence) == len(figures)
    assert {e.item_index for e in result.evidence} == set(range(len(figures)))
    assert all(e.kind == "figures" for e in result.evidence)
    assert [e.page_from for e in result.evidence] == [f["page"] for f in figures]
    # the items carry their absolute ordinals
    assert [f["ordinal"] for f in figures] == list(range(len(figures)))

    # the second page reaches the omitted figures
    result2 = await _execute(ctx, "get_figures", {"offset": content["next_offset"]})
    assert result2.error is None
    figures2 = result2.content["figures"]
    assert figures2, "the omitted figures are reachable through offset"
    assert [f["ordinal"] for f in figures2] == list(
        range(len(figures), len(figures) + len(figures2))
    )
    assert result2.content["offset"] == len(figures)
    assert {e.item_index for e in result2.evidence} == set(range(len(figures2)))
    together = {f["ordinal"] for f in figures} | {f["ordinal"] for f in figures2}
    assert len(together) == len(figures) + len(figures2), "the pages do not overlap"

    # an offset past the end is an error as data
    result3 = await _execute(ctx, "get_figures", {"offset": n})
    assert result3.error is not None and result3.error.code == "invalid_arguments"
    assert "past the end" in result3.error.message


async def test_get_figures_unknown_paper_is_paper_not_found(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with seeded(session_factory) as session:
        user = await make_user(session)
    ctx = _ctx(session_factory, user.id)
    result = await _execute(ctx, "get_figures", {"paper": "nope2099"})
    assert result.error is not None and result.error.code == "paper_not_found"


async def test_get_figures_on_both_surfaces_with_a_flat_schema(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """The tool is defined once and projected on both surfaces; its JSON Schema is flat (no
    ``$ref``/``$defs`` — Mistral rejects them); the MCP surface serves it; the activity line comes
    from the validated arguments."""
    registry = build_tool_registry()
    for surface in (ToolSurface.CHAT, ToolSurface.MCP):
        tools = {t.name: t for t in registry.chat_tools(surface)}
        assert "get_figures" in tools
        encoded = json.dumps(tools["get_figures"].parameters)
        assert "$ref" not in encoded and "$defs" not in encoded
        description = tools["get_figures"].description
        assert description
        # the description is consistent with what the tool returns: kind + label (the number as
        # written), not "Figure 3"-style labels
        assert '"figure"' in description and '"table"' in description
        assert "label" in description and '"S1"' in description
        # the offset argument is a flat optional integer
        offset = tools["get_figures"].parameters["properties"]["offset"]
        assert offset["type"] == "integer" and offset["minimum"] == 0 and offset["default"] == 0
        spec = next(s for s in registry.specs(surface) if s.name == "get_figures")
        assert spec.read_only is True

    async with seeded(session_factory) as session:
        user = await make_user(session)
    paper = await _seed_paper(session_factory, title="BERT", citation_key="devlin2019bert")
    await _add_figures(
        session_factory,
        paper,
        [{"ordinal": 0, "kind": "figure", "label": "1", "caption": "A caption.", "page": 3}],
    )
    mcp_ctx = _ctx(session_factory, user.id, surface=ToolSurface.MCP)
    result = await _execute(mcp_ctx, "get_figures", {"paper": "devlin2019bert"})
    assert result.error is None and len(result.content["figures"]) == 1

    assert (
        registry.describe("get_figures", json.dumps({"paper": "devlin2019bert"}))
        == "Listed the figures and tables of devlin2019bert"
    )
    assert (
        registry.describe("get_figures", json.dumps({}))
        == "Listed the figures and tables of the scope paper"
    )
