"""Model tests for the T14 sprint-2 schema (migration 0007): parsing + analysis tables,
LLM ops tables, the new PG enums, the ``papers`` embedding columns and the seeded settings.

Each test runs inside the ``db_session`` fixture's transaction, which is rolled back after the
test, so nothing here persists.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ClassificationSource, LlmTask, SectionKind, SettingKey
from paperz.contracts.llm import DEFAULT_EMBED_MODEL, DEFAULT_LLM_MODEL, EMBEDDING_DIM
from paperz.models.analysis import (
    Chunk,
    CitationClassification,
    CitationType,
    PaperClassification,
    PaperSection,
    PaperText,
    PaperType,
    Summary,
)
from paperz.models.enums import PG_ENUMS
from paperz.models.llm import LlmCache, LlmUsage, PromptTemplate
from paperz.models.ops import Setting
from paperz.models.papers import Citation, Paper
from paperz.models.users import User

EXPECTED_S2_TABLES = {
    "paper_texts",
    "paper_sections",
    "chunks",
    "paper_types",
    "citation_types",
    "paper_classifications",
    "citation_classifications",
    "summaries",
    "prompt_templates",
    "llm_cache",
    "llm_usage",
}


@pytest.fixture(autouse=True)
async def _clear_t17_seeded_taxonomy(db_session: AsyncSession) -> None:
    """T17's migration 0008 seeds version-1 active rows into ``paper_types`` / ``citation_types``
    / ``prompt_templates``. These tests create their own taxonomy rows with the same keys, so each
    test starts from empty tables (the outer transaction rolls the delete back)."""
    for table in ("prompt_templates", "citation_types", "paper_types"):
        await db_session.execute(text(f"DELETE FROM {table}"))


async def make_user(db_session: AsyncSession, email: str = "alice@example.com") -> User:
    user = User(email=email, password_hash="argon2id$placeholder", name="Alice")
    db_session.add(user)
    await db_session.flush()
    return user


async def make_paper(db_session: AsyncSession, title: str = "A paper", **kwargs: Any) -> Paper:
    paper = Paper(title=title, **kwargs)
    db_session.add(paper)
    await db_session.flush()
    return paper


async def make_paper_type(
    db_session: AsyncSession, key: str = "method", version: int = 1, active: bool = True
) -> PaperType:
    row = PaperType(
        key=key,
        name=key.title(),
        description=f"{key} paper",
        summary_schema={"type": "object", "properties": {"problem": {"type": "string"}}},
        summary_instructions="Summarize as a method paper.",
        secondary_fields=["code_availability"],
        active=active,
        version=version,
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def make_citation_type(
    db_session: AsyncSession, key: str = "uses_method", version: int = 1, active: bool = True
) -> CitationType:
    row = CitationType(
        key=key,
        name=key.replace("_", " ").title(),
        description=f"B uses A's {key}",
        prompt_hint="hint",
        active=active,
        version=version,
    )
    db_session.add(row)
    await db_session.flush()
    return row


@pytest.mark.db
async def test_s2_tables_round_trip(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    paper = await make_paper(
        db_session,
        title="Graph neural networks",
        embedding=[0.01 * i for i in range(EMBEDDING_DIM)],
        embedding_model="mistral/mistral-embed",
    )
    other = await make_paper(db_session, title="Cited paper")
    paper_type = await make_paper_type(db_session)
    citation_type = await make_citation_type(db_session)

    db_session.add(
        PaperText(
            paper_id=paper.id,
            tei_storage_key="tei/ab/cd/x.xml",
            parsed_at=datetime.now(UTC),
            grobid_version="0.9.1",
        )
    )
    section = PaperSection(
        paper_id=paper.id,
        ordinal=0,
        kind=SectionKind.METHODS,
        heading="Methods",
        number="3.1",
        text="We propose ...",
        page_from=2,
        page_to=4,
    )
    db_session.add(section)
    await db_session.flush()
    chunk = Chunk(
        paper_id=paper.id,
        section_id=section.id,
        ordinal=0,
        text="We propose ...",
        page_from=2,
        page_to=2,
        embedding=[0.5] * EMBEDDING_DIM,
        embedding_model="mistral/mistral-embed",
    )
    db_session.add(chunk)
    # Human and LLM classification rows coexist for the same paper (source is in the key).
    db_session.add(
        PaperClassification(
            paper_id=paper.id,
            primary_type_id=paper_type.id,
            secondary_type_ids=[],
            confidence=0.9,
            rationale="New method.",
            source=ClassificationSource.LLM,
            model=DEFAULT_LLM_MODEL,
            prompt_version="prompt=1;paper_types=1",
            paper_type_version=1,
        )
    )
    db_session.add(
        PaperClassification(
            paper_id=paper.id,
            primary_type_id=paper_type.id,
            confidence=None,
            rationale=None,
            source=ClassificationSource.HUMAN,
        )
    )
    citation = Citation(
        citing_id=paper.id,
        cited_id=other.id,
        sources=["s2"],
        contexts=[
            {"sentence": "We build on [3].", "section_kind": "intro", "page": 1, "source": "grobid"}
        ],
    )
    db_session.add(citation)
    await db_session.flush()
    # One llm and one human row per (citation, type).
    for source in (ClassificationSource.LLM, ClassificationSource.HUMAN):
        db_session.add(
            CitationClassification(
                citation_id=citation.id,
                citation_type_id=citation_type.id,
                confidence=0.8 if source == ClassificationSource.LLM else None,
                rationale="Because." if source == ClassificationSource.LLM else None,
                source=source,
                model=DEFAULT_LLM_MODEL if source == ClassificationSource.LLM else None,
                prompt_version="prompt=1;citation_types=1"
                if source == ClassificationSource.LLM
                else None,
                citation_type_version=1 if source == ClassificationSource.LLM else None,
            )
        )
    db_session.add(
        Summary(
            paper_id=paper.id,
            version=1,
            primary_type_id=paper_type.id,
            content={"problem": "...", "tldr": "...", "contributions": ["..."]},
            tldr="We propose X.",
            model=DEFAULT_LLM_MODEL,
            prompt_version="prompt=2;paper_types=1",
            paper_type_version=1,
        )
    )
    db_session.add(
        PromptTemplate(
            task=LlmTask.SUMMARIZE,
            version=2,
            system="sys",
            user="user {{ title }}",
            created_by=user.id,
        )
    )
    db_session.add(
        LlmCache(
            key="abc123",
            task=LlmTask.SUMMARIZE,
            model=DEFAULT_LLM_MODEL,
            prompt_version="prompt=2;paper_types=1",
            output={"tldr": "..."},
            input_tokens=100,
            output_tokens=50,
            cost_usd=Decimal("0.000105"),
        )
    )
    db_session.add(
        LlmUsage(
            task=LlmTask.CLASSIFY_TYPE,
            model=DEFAULT_LLM_MODEL,
            input_tokens=10,
            output_tokens=5,
            cost_usd=Decimal("0.000017"),
            cached=False,
            paper_id=paper.id,
        )
    )
    db_session.add(
        LlmUsage(
            task=LlmTask.EMBED,
            model=DEFAULT_EMBED_MODEL,
            input_tokens=0,
            output_tokens=0,
            cached=True,
        )
    )
    await db_session.flush()

    ids = {
        "paper": paper.id,
        "section": section.id,
        "chunk": chunk.id,
        "citation": citation.id,
        "paper_type": paper_type.id,
        "user": user.id,
    }
    db_session.expire_all()

    loaded_paper = (
        await db_session.execute(select(Paper).where(Paper.id == ids["paper"]))
    ).scalar_one()
    assert loaded_paper.embedding is not None and len(loaded_paper.embedding) == EMBEDDING_DIM
    assert loaded_paper.embedding[1] == pytest.approx(0.01)
    assert loaded_paper.embedding_model == "mistral/mistral-embed"

    loaded_text = (
        await db_session.execute(select(PaperText).where(PaperText.paper_id == ids["paper"]))
    ).scalar_one()
    assert loaded_text.tei_storage_key == "tei/ab/cd/x.xml"
    assert loaded_text.grobid_version == "0.9.1"
    assert loaded_text.parsed_at is not None

    loaded_section = (
        await db_session.execute(select(PaperSection).where(PaperSection.id == ids["section"]))
    ).scalar_one()
    assert loaded_section.kind == SectionKind.METHODS  # native enum round-trips as the member
    assert loaded_section.kind.value == "methods"
    assert loaded_section.number == "3.1" and loaded_section.page_from == 2

    loaded_chunk = (
        await db_session.execute(select(Chunk).where(Chunk.id == ids["chunk"]))
    ).scalar_one()
    assert loaded_chunk.section_id == ids["section"]
    assert loaded_chunk.embedding is not None and len(loaded_chunk.embedding) == EMBEDDING_DIM
    assert loaded_chunk.embedding_model == "mistral/mistral-embed"
    assert loaded_chunk.tsv is None  # maintained by SQL (to_tsvector), NULL until then

    classifications = (
        (
            await db_session.execute(
                select(PaperClassification).where(PaperClassification.paper_id == ids["paper"])
            )
        )
        .scalars()
        .all()
    )
    by_source = {c.source: c for c in classifications}
    assert set(by_source) == {ClassificationSource.LLM, ClassificationSource.HUMAN}
    llm_row, human_row = by_source[ClassificationSource.LLM], by_source[ClassificationSource.HUMAN]
    assert llm_row.model == DEFAULT_LLM_MODEL and llm_row.prompt_version == "prompt=1;paper_types=1"
    assert llm_row.paper_type_version == 1 and llm_row.stale is False
    assert llm_row.primary_type_id == ids["paper_type"]
    assert human_row.model is None and human_row.prompt_version is None

    loaded_citation = (
        await db_session.execute(select(Citation).where(Citation.id == ids["citation"]))
    ).scalar_one()
    assert loaded_citation.contexts == [
        {"sentence": "We build on [3].", "section_kind": "intro", "page": 1, "source": "grobid"}
    ]

    cc = (
        (
            await db_session.execute(
                select(CitationClassification).where(
                    CitationClassification.citation_id == ids["citation"]
                )
            )
        )
        .scalars()
        .all()
    )
    assert {row.source for row in cc} == {ClassificationSource.LLM, ClassificationSource.HUMAN}
    assert all(row.stale is False for row in cc)

    summary = (
        await db_session.execute(select(Summary).where(Summary.paper_id == ids["paper"]))
    ).scalar_one()
    assert summary.version == 1 and summary.tldr == "We propose X."
    assert summary.content["contributions"] == ["..."]
    assert summary.stale is False

    template = (await db_session.execute(select(PromptTemplate))).scalar_one()
    assert template.task == LlmTask.SUMMARIZE and template.version == 2 and template.active is True
    assert template.created_by == ids["user"]

    cache = (await db_session.execute(select(LlmCache))).scalar_one()
    assert cache.key == "abc123" and cache.output == {"tldr": "..."}
    assert cache.cost_usd == Decimal("0.000105")

    usages = (await db_session.execute(select(LlmUsage).order_by(LlmUsage.task))).scalars().all()
    assert [u.task for u in usages] == [LlmTask.CLASSIFY_TYPE, LlmTask.EMBED]
    assert usages[0].paper_id == ids["paper"] and usages[0].cached is False
    assert usages[1].cached is True and usages[1].paper_id is None
    assert usages[1].label_id is None


@pytest.mark.db
async def test_embedding_columns_and_cosine_search(db_session: AsyncSession) -> None:
    near = await make_paper(db_session, title="near", embedding=[1.0] + [0.0] * (EMBEDDING_DIM - 1))
    await make_paper(db_session, title="far", embedding=[0.0, 1.0] + [0.0] * (EMBEDDING_DIM - 2))
    novec = await make_paper(db_session, title="no vector")
    probe = str([1.0] + [0.0] * (EMBEDDING_DIM - 1))
    # Exact scan: the HNSW index is approximate, and dead entries left by earlier rolled-back
    # tests can hide rows from an index scan on this tiny table.
    await db_session.execute(text("SET LOCAL enable_indexscan = off"))
    rows = (
        (
            await db_session.execute(
                text(
                    "SELECT title FROM papers "
                    "WHERE embedding IS NOT NULL "
                    "ORDER BY embedding <=> CAST(:probe AS vector) LIMIT 2"
                ),
                {"probe": probe},
            )
        )
        .scalars()
        .all()
    )
    assert rows == ["near", "far"]
    assert near.embedding is not None and len(near.embedding) == EMBEDDING_DIM
    assert novec.embedding is None and novec.embedding_model is None


@pytest.mark.db
async def test_hnsw_and_gin_indexes_exist(db_session: AsyncSession) -> None:
    rows = (
        await db_session.execute(
            text(
                "SELECT i.relname, am.amname, pg_get_indexdef(i.oid) FROM pg_index ix "
                "JOIN pg_class i ON i.oid = ix.indexrelid "
                "JOIN pg_class t ON t.oid = ix.indrelid "
                "JOIN pg_namespace n ON n.oid = t.relnamespace "
                "JOIN pg_am am ON am.oid = i.relam "
                "WHERE n.nspname = 'public' AND t.relname IN ('papers', 'chunks') "
                "AND i.relname IN ('ix_papers_embedding', 'ix_chunks_embedding', 'ix_chunks_tsv')"
            )
        )
    ).all()
    by_name = {row[0]: (row[1], row[2]) for row in rows}
    assert set(by_name) == {"ix_papers_embedding", "ix_chunks_embedding", "ix_chunks_tsv"}
    assert by_name["ix_papers_embedding"][0] == "hnsw"
    assert "vector_cosine_ops" in by_name["ix_papers_embedding"][1]
    assert by_name["ix_chunks_embedding"][0] == "hnsw"
    assert "vector_cosine_ops" in by_name["ix_chunks_embedding"][1]
    assert by_name["ix_chunks_tsv"][0] == "gin"


@pytest.mark.db
async def test_chunk_tsv_full_text_search(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    section = PaperSection(paper_id=paper.id, ordinal=0, kind=SectionKind.RESULTS, text="...")
    db_session.add(section)
    await db_session.flush()
    chunk = Chunk(
        paper_id=paper.id, section_id=section.id, ordinal=0, text="graph transformer attention"
    )
    db_session.add(chunk)
    await db_session.flush()
    await db_session.execute(
        text("UPDATE chunks SET tsv = to_tsvector('simple', text) WHERE id = :id"), {"id": chunk.id}
    )
    hits = (
        (
            await db_session.execute(
                text("SELECT id FROM chunks WHERE tsv @@ to_tsquery('simple', 'transformer')")
            )
        )
        .scalars()
        .all()
    )
    assert hits == [chunk.id]


@pytest.mark.db
async def test_taxonomy_versioning_and_single_active_row(db_session: AsyncSession) -> None:
    v1 = await make_paper_type(db_session, key="method", version=1, active=True)
    # Same key, new version: allowed (old row must be deactivated first to keep one active).
    v1.active = False
    await db_session.flush()
    v2 = await make_paper_type(db_session, key="method", version=2, active=True)
    assert v2.id != v1.id
    # Duplicate (key, version) is rejected.
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(PaperType(key="method", name="dup", version=2))
            await db_session.flush()
    # A second active row for the same key is rejected (partial unique index).
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(PaperType(key="method", name="dup2", version=3, active=True))
            await db_session.flush()
    # Another key is fine, and deactivating v2 allows a new active version.
    await make_paper_type(db_session, key="observation", version=1, active=True)
    v2.active = False
    await db_session.flush()
    await make_paper_type(db_session, key="method", version=3, active=True)

    # Same rules for citation types.
    c1 = await make_citation_type(db_session, key="uses_data", version=1, active=True)
    c1.active = False
    await db_session.flush()
    await make_citation_type(db_session, key="uses_data", version=2, active=True)
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(CitationType(key="uses_data", name="dup", version=2))
            await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(CitationType(key="uses_data", name="dup2", version=3, active=True))
            await db_session.flush()


@pytest.mark.db
async def test_prompt_templates_one_active_per_task(db_session: AsyncSession) -> None:
    db_session.add(PromptTemplate(task=LlmTask.CLASSIFY_TYPE, version=1, system="s", user="u"))
    await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                PromptTemplate(task=LlmTask.CLASSIFY_TYPE, version=1, system="s", user="u")
            )
            await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                PromptTemplate(
                    task=LlmTask.CLASSIFY_TYPE, version=2, system="s", user="u", active=True
                )
            )
            await db_session.flush()
    # Deactivating version 1 frees the active slot; another task is independent.
    row = (await db_session.execute(select(PromptTemplate))).scalar_one()
    row.active = False
    await db_session.flush()
    db_session.add(PromptTemplate(task=LlmTask.CLASSIFY_TYPE, version=2, system="s2", user="u2"))
    db_session.add(PromptTemplate(task=LlmTask.EMBED, version=1, system="s", user="u"))
    await db_session.flush()


@pytest.mark.db
async def test_llm_and_human_classification_rows_coexist(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    paper_type = await make_paper_type(db_session)
    other = await make_paper(db_session, title="cited")
    citation = Citation(citing_id=paper.id, cited_id=other.id, sources=["s2"])
    db_session.add(citation)
    await db_session.flush()
    citation_type = await make_citation_type(db_session)

    # One llm row + one human row per paper.
    for source in (ClassificationSource.LLM, ClassificationSource.HUMAN):
        db_session.add(
            PaperClassification(paper_id=paper.id, primary_type_id=paper_type.id, source=source)
        )
    await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                PaperClassification(
                    paper_id=paper.id,
                    primary_type_id=paper_type.id,
                    source=ClassificationSource.LLM,
                )
            )
            await db_session.flush()

    # One llm row + one human row per (citation, type); another type is a separate row.
    for source in (ClassificationSource.LLM, ClassificationSource.HUMAN):
        db_session.add(
            CitationClassification(
                citation_id=citation.id, citation_type_id=citation_type.id, source=source
            )
        )
    other_type = await make_citation_type(db_session, key="background")
    db_session.add(
        CitationClassification(
            citation_id=citation.id, citation_type_id=other_type.id, source=ClassificationSource.LLM
        )
    )
    await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                CitationClassification(
                    citation_id=citation.id,
                    citation_type_id=citation_type.id,
                    source=ClassificationSource.LLM,
                )
            )
            await db_session.flush()
    rows = (
        (
            await db_session.execute(
                select(CitationClassification).where(
                    CitationClassification.citation_id == citation.id
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 3


@pytest.mark.db
async def test_summaries_versioned_per_paper_and_llm_cache_key_pk(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    paper_type = await make_paper_type(db_session)
    for version in (1, 2):
        db_session.add(
            Summary(
                paper_id=paper.id,
                version=version,
                primary_type_id=paper_type.id,
                content={"v": version},
            )
        )
    await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                Summary(paper_id=paper.id, version=2, primary_type_id=paper_type.id, content={})
            )
            await db_session.flush()
    # Another paper may reuse version numbers.
    other = await make_paper(db_session, title="other")
    db_session.add(Summary(paper_id=other.id, version=1, primary_type_id=paper_type.id, content={}))
    await db_session.flush()

    db_session.add(
        LlmCache(
            key="k1",
            task=LlmTask.EMBED,
            model=DEFAULT_EMBED_MODEL,
            prompt_version="p=1",
            output={},
            input_tokens=1,
            output_tokens=1,
        )
    )
    await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                LlmCache(
                    key="k1",
                    task=LlmTask.EMBED,
                    model=DEFAULT_EMBED_MODEL,
                    prompt_version="p=1",
                    output={},
                    input_tokens=1,
                    output_tokens=1,
                )
            )
            await db_session.flush()


@pytest.mark.db
async def test_new_pg_enums_match_contracts(db_session: AsyncSession) -> None:
    rows = (
        await db_session.execute(
            text(
                "SELECT t.typname, e.enumlabel FROM pg_enum e "
                "JOIN pg_type t ON t.oid = e.enumtypid "
                "JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname = 'public' "
                "AND t.typname IN ('section_kind', 'classification_source', 'llm_task') "
                "ORDER BY t.typname, e.enumsortorder"
            )
        )
    ).all()
    db_enums: dict[str, list[str]] = {}
    for typname, label in rows:
        db_enums.setdefault(str(typname), []).append(str(label))
    assert db_enums == {name: PG_ENUMS[name] for name in PG_ENUMS if name in db_enums}
    assert set(db_enums) == {"section_kind", "classification_source", "llm_task"}


@pytest.mark.db
async def test_paper_cascade_and_taxonomy_restrict(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    other = await make_paper(db_session, title="cited")
    paper_type = await make_paper_type(db_session)
    citation_type = await make_citation_type(db_session)
    section = PaperSection(paper_id=paper.id, ordinal=0, kind=SectionKind.OTHER, text="t")
    db_session.add(section)
    await db_session.flush()
    db_session.add(Chunk(paper_id=paper.id, section_id=section.id, ordinal=0, text="t"))
    db_session.add(PaperClassification(paper_id=paper.id, primary_type_id=paper_type.id))
    db_session.add(Summary(paper_id=paper.id, version=1, primary_type_id=paper_type.id, content={}))
    citation = Citation(citing_id=paper.id, cited_id=other.id)
    db_session.add(citation)
    await db_session.flush()
    db_session.add(
        CitationClassification(citation_id=citation.id, citation_type_id=citation_type.id)
    )
    db_session.add(
        LlmUsage(
            task=LlmTask.EMBED,
            model=DEFAULT_EMBED_MODEL,
            input_tokens=1,
            output_tokens=1,
            paper_id=paper.id,
        )
    )
    await db_session.flush()

    # A referenced taxonomy row cannot be deleted (RESTRICT).
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.delete(paper_type)
            await db_session.flush()

    # Deleting the paper cascades to its parse/analysis rows and NULLs llm_usage.paper_id.
    paper_id = paper.id
    await db_session.delete(paper)
    await db_session.flush()
    assert (
        await db_session.execute(select(Chunk).where(Chunk.paper_id == paper_id))
    ).scalars().all() == []
    assert (
        await db_session.execute(select(PaperSection).where(PaperSection.paper_id == paper_id))
    ).scalars().all() == []
    assert (
        await db_session.execute(
            select(PaperClassification).where(PaperClassification.paper_id == paper_id)
        )
    ).scalars().all() == []
    assert (
        await db_session.execute(select(Summary).where(Summary.paper_id == paper_id))
    ).scalars().all() == []
    usage = (await db_session.execute(select(LlmUsage))).scalar_one()
    assert usage.paper_id is None


@pytest.mark.db
async def test_sprint2_settings_seeds(db_session: AsyncSession) -> None:
    """Migration 0007 seeds the LLM settings (models per task, parallelism, rate limit, prices)."""
    rows = (await db_session.execute(select(Setting))).scalars().all()
    settings = {row.key: row.value for row in rows}
    expected_models = {task.value: DEFAULT_LLM_MODEL for task in LlmTask if task != LlmTask.EMBED}
    expected_models[LlmTask.EMBED.value] = DEFAULT_EMBED_MODEL
    assert settings[SettingKey.LLM_MODELS] == expected_models
    assert settings[SettingKey.LLM_MAX_PARALLEL] == 4
    assert settings[SettingKey.LLM_REQUESTS_PER_S] == 1.0
    assert settings[SettingKey.LLM_PRICES] == {}


@pytest.mark.db
async def test_s2_tables_registered_in_metadata(db_session: AsyncSession) -> None:
    from paperz.models import Base

    result = await db_session.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    )
    db_tables = set(result.scalars())
    assert db_tables >= EXPECTED_S2_TABLES
    assert set(Base.metadata.tables) >= EXPECTED_S2_TABLES
