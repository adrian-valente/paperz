"""Tests for a re-parse keeps chunk embeddings, and the embed sub-step is scheduled when only
``parse`` runs.

Two halves:

- :func:`paperz.pipeline.chunking.store_chunks` replaces all chunk rows but carries over
 ``embedding``/``embedding_model`` for every new chunk whose text is identical to an old chunk
 of the same paper (matched by :func:`~paperz.pipeline.chunking.chunk_text_hash`, a sha256 of the
 whitespace-normalized text);
- the parse step (``paperz.pipeline.steps.parse``) schedules the ``embed`` sub-step **in the same
 queue item** when a reprocess with ``steps=[parse]`` leaves chunks unembedded: it appends
 ``analyze`` to ``queue_items.steps`` and ``embed`` to ``queue_items.analysis_substeps``, and the
 runner (``paperz.pipeline.base.Pipeline.run_item``) re-reads the item's step set at every step
 boundary, so ``analyze`` runs restricted to ``embed``. When every chunk's text is unchanged, no
 scheduling happens and ``analyze`` does not run at all.

Driven through the real dispatcher + runner with the recorded GROBID fixture and the LLM fake —
no network, no real LLM.
"""

import uuid
from collections.abc import Mapping

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.blobstore import sha256_hex
from paperz.contracts.domain import (
    ArtifactKind,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SectionKind,
)
from paperz.contracts.fakes import FakeGrobidClient, FakeLlmClient, InMemoryBlobStore
from paperz.contracts.llm import EMBEDDING_DIM
from paperz.contracts.pipeline import PIPELINE_ORDER, Step, StepName
from paperz.llm.defaults import ensure_defaults
from paperz.llm.pg_repos import PgPromptRepo
from paperz.llm.settings import DbSettingsReader
from paperz.models.analysis import Chunk, PaperSection
from paperz.models.papers import Artifact, Paper
from paperz.models.queue import QueueItem
from paperz.pipeline.base import NoopStep, Pipeline
from paperz.pipeline.chunking import ChunkDraft, chunk_text_hash, store_chunks
from paperz.pipeline.steps.analyze import AnalyzeStep
from paperz.pipeline.steps.parse import ParseStep
from paperz.queue.dispatcher import Dispatcher
from tests.grobid_fixture_support import load_tei
from tests.test_queue_support import TEST_POLL, get_item, make_item
from tests.test_queue_support import db_sm as db_sm  # fixture re-export
from tests.test_steps_parse import pdf_bytes

pytestmark = pytest.mark.db

# The TEI served by the fake GROBID: TransTab (arXiv, CC BY 4.0) publicly, the arXiv
# "Attention" recording privately (its licence forbids redistribution).
TEI_PARAMS = [
    pytest.param("arxiv_2205_09328_transtab", id="arxiv_2205_09328_transtab"),
    pytest.param(
        "arxiv_1706_03762_attention",
        id="arxiv_1706_03762_attention [private]",
        marks=pytest.mark.private_fixtures,
    ),
]


def vec(seed: float = 0.01) -> list[float]:
    return [seed] * EMBEDDING_DIM


# --- store_chunks keeps embeddings of identical texts -------------------------------------------


async def test_store_chunks_keeps_embeddings_of_unchanged_texts(db_session: AsyncSession) -> None:
    paper = Paper(doi="10.5555/t42-chunks", title="Chunks", year=2024)
    db_session.add(paper)
    await db_session.flush()
    section = PaperSection(
        paper_id=paper.id, ordinal=0, kind=SectionKind.OTHER, heading="1 Intro", text="old text"
    )
    db_session.add(section)
    await db_session.flush()
    section_ids = {0: section.id}

    # first parse: two chunks, then the embed sub-step embedded them
    first = [
        ChunkDraft(ordinal=0, section_ordinal=0, text="alpha beta gamma.", page_from=1, page_to=1),
        ChunkDraft(ordinal=1, section_ordinal=0, text="delta epsilon.", page_from=2, page_to=2),
    ]
    assert await store_chunks(db_session, paper.id, section_ids, first) == 2
    rows = (
        (
            await db_session.execute(
                select(Chunk).where(Chunk.paper_id == paper.id).order_by(Chunk.ordinal)
            )
        )
        .scalars()
        .all()
    )
    rows[0].embedding = vec(0.1)
    rows[0].embedding_model = "mistral-embed"
    rows[1].embedding = vec(0.2)
    rows[1].embedding_model = "mistral-embed"
    await db_session.flush()

    # re-parse: chunk 0 unchanged (with different whitespace), chunk 1 changed, chunk 2 new
    second = [
        ChunkDraft(
            ordinal=0, section_ordinal=0, text="  alpha   beta\ngamma. ", page_from=1, page_to=1
        ),
        ChunkDraft(
            ordinal=1, section_ordinal=0, text="delta epsilon zeta.", page_from=2, page_to=2
        ),
        ChunkDraft(
            ordinal=2, section_ordinal=0, text="a brand new passage.", page_from=3, page_to=3
        ),
    ]
    assert await store_chunks(db_session, paper.id, section_ids, second) == 3
    rows = (
        (
            await db_session.execute(
                select(Chunk).where(Chunk.paper_id == paper.id).order_by(Chunk.ordinal)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 3
    # unchanged text (hash over the normalized text): embedding + model kept
    assert rows[0].text == "  alpha   beta\ngamma. "
    assert rows[0].embedding == vec(0.1)
    assert rows[0].embedding_model == "mistral-embed"
    # changed text: no embedding (the embed sub-step will fill it)
    assert rows[1].embedding is None and rows[1].embedding_model is None
    # new text: no embedding
    assert rows[2].embedding is None and rows[2].embedding_model is None
    # tsv is still filled for all rows
    assert all(row.tsv is not None for row in rows)


async def test_store_chunks_first_parse_leaves_embeddings_null(db_session: AsyncSession) -> None:
    paper = Paper(doi="10.5555/t42-chunks-first", title="Chunks", year=2024)
    db_session.add(paper)
    await db_session.flush()
    drafts = [
        ChunkDraft(ordinal=0, section_ordinal=0, text="only chunk here.", page_from=1, page_to=1)
    ]
    await store_chunks(db_session, paper.id, {}, drafts)
    rows = (
        (await db_session.execute(select(Chunk).where(Chunk.paper_id == paper.id))).scalars().all()
    )
    assert len(rows) == 1
    assert rows[0].embedding is None and rows[0].embedding_model is None


def test_chunk_text_hash_normalizes_whitespace() -> None:
    assert chunk_text_hash("a  b\nc") == chunk_text_hash("a b c")
    assert chunk_text_hash("a b c") != chunk_text_hash("a b d")


# --- end to end through the real runner: reprocess steps=[parse] schedules embed in the same item


def make_pipeline(
    db_sm: async_sessionmaker[AsyncSession], real: Mapping[StepName, Step]
) -> Pipeline:
    steps: dict[StepName, Step] = {name: NoopStep(name) for name in PIPELINE_ORDER}
    steps.update(real)
    return Pipeline(steps)


async def seed_pdf_paper(
    sm: async_sessionmaker[AsyncSession], store: InMemoryBlobStore, tei: str, pdf: bytes
) -> tuple[uuid.UUID, str]:
    async with sm() as session, session.begin():
        await ensure_defaults(session)
        paper = Paper(
            doi=f"10.5555/t42-run-{uuid.uuid4().hex[:8]}",
            title="Runner paper",
            year=2024,
            pdf_status=PdfStatus.FOUND,
        )
        session.add(paper)
        await session.flush()
        blob = await store.put(pdf, namespace="pdf", ext="pdf")
        session.add(
            Artifact(
                paper_id=paper.id,
                kind=ArtifactKind.PDF,
                url="https://pdf.example/x.pdf",
                storage_key=blob.key,
                sha256=blob.sha256,
                mime="application/pdf",
                source="s2",
            )
        )
        await session.flush()
        return paper.id, blob.sha256


async def run_next_item(
    db_sm: async_sessionmaker[AsyncSession], pipeline: Pipeline
) -> tuple[uuid.UUID, QueueItemState]:
    dispatcher = Dispatcher(db_sm, pipeline, TEST_POLL)
    item_id = await dispatcher.claim_next()
    assert item_id is not None
    return item_id, await dispatcher.process_claimed(item_id)


async def chunks_of(sm: async_sessionmaker[AsyncSession], paper_id: uuid.UUID) -> list[Chunk]:
    async with sm() as session:
        return list(
            (
                await session.execute(
                    select(Chunk).where(Chunk.paper_id == paper_id).order_by(Chunk.ordinal)
                )
            )
            .scalars()
            .all()
        )


@pytest.mark.parametrize("tei_name", TEI_PARAMS)
async def test_reprocess_parse_only_schedules_embed_in_the_same_queue_item(
    db_sm: async_sessionmaker[AsyncSession], tei_name: str
) -> None:
    tei = load_tei(tei_name)
    pdf = pdf_bytes("t42-runner")
    store = InMemoryBlobStore()
    paper_id, _sha = await seed_pdf_paper(db_sm, store, tei, pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): tei})
    llm = FakeLlmClient()
    parse_step = ParseStep(grobid=grobid, blob_store=store)  # no clients: skip title search
    analyze_step = AnalyzeStep(
        llm=llm, prompts=PgPromptRepo(db_sm), settings_reader=DbSettingsReader(db_sm)
    )
    pipeline = make_pipeline(db_sm, {StepName.PARSE: parse_step, StepName.ANALYZE: analyze_step})

    # a reprocess restricted to [parse]
    async with db_sm() as session, session.begin():
        paper = await session.get(Paper, paper_id)
        assert paper is not None
        await make_item(
            session,
            paper,
            kind=QueueItemKind.REPROCESS,
            priority=80,
            start_step=StepName.PARSE,
            steps=[StepName.PARSE],
        )

    item_id, result = await run_next_item(db_sm, pipeline)
    assert result is QueueItemState.DONE

    rows = await chunks_of(db_sm, paper_id)
    assert rows and all(row.embedding is not None for row in rows), "no chunk may stay unembedded"
    assert all(row.embedding_model for row in rows)
    # the embed sub-step ran in the SAME queue item, restricted to [embed]
    async with db_sm() as session:
        item = await get_item(session, item_id)
    assert item.steps is not None and StepName.ANALYZE in item.steps
    assert item.analysis_substeps == [AnalysisSubstepName.EMBED]
    # the LLM fake embedded the paper text and the chunks (embed is the only sub-step that ran)
    assert {call.task for call in llm.calls} == set()  # complete_structured never called
    assert llm.embedded  # embed was called
    assert any(row.text in llm.embedded for row in rows)


@pytest.mark.parametrize("tei_name", TEI_PARAMS)
async def test_reparse_with_unchanged_chunk_texts_does_not_schedule_embed(
    db_sm: async_sessionmaker[AsyncSession], tei_name: str
) -> None:
    """Second re-parse of the same PDF: every chunk text is identical, so the embeddings are kept
    by ``store_chunks`` and no embed sub-step is scheduled (analyze does not run at all)."""
    tei = load_tei(tei_name)
    pdf = pdf_bytes("t42-runner-2")
    store = InMemoryBlobStore()
    paper_id, _sha = await seed_pdf_paper(db_sm, store, tei, pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): tei})
    llm = FakeLlmClient()
    parse_step = ParseStep(grobid=grobid, blob_store=store)
    analyze_step = AnalyzeStep(
        llm=llm, prompts=PgPromptRepo(db_sm), settings_reader=DbSettingsReader(db_sm)
    )
    pipeline = make_pipeline(db_sm, {StepName.PARSE: parse_step, StepName.ANALYZE: analyze_step})

    # first run: parse only, embed scheduled and run
    async with db_sm() as session, session.begin():
        paper = await session.get(Paper, paper_id)
        assert paper is not None
        await make_item(
            session,
            paper,
            kind=QueueItemKind.REPROCESS,
            priority=80,
            start_step=StepName.PARSE,
            steps=[StepName.PARSE],
        )
    _item1, result1 = await run_next_item(db_sm, pipeline)
    assert result1 is QueueItemState.DONE
    first_rows = await chunks_of(db_sm, paper_id)
    assert first_rows and all(row.embedding is not None for row in first_rows)
    embedded_texts = {row.text: list(row.embedding or []) for row in first_rows}

    # second run: same PDF -> identical chunk texts -> embeddings kept, no scheduling
    llm2 = FakeLlmClient()
    parse_step2 = ParseStep(grobid=grobid, blob_store=store)
    analyze_step2 = AnalyzeStep(
        llm=llm2, prompts=PgPromptRepo(db_sm), settings_reader=DbSettingsReader(db_sm)
    )
    pipeline2 = make_pipeline(db_sm, {StepName.PARSE: parse_step2, StepName.ANALYZE: analyze_step2})
    async with db_sm() as session, session.begin():
        paper = await session.get(Paper, paper_id)
        assert paper is not None
        await make_item(
            session,
            paper,
            kind=QueueItemKind.REPROCESS,
            priority=80,
            start_step=StepName.PARSE,
            steps=[StepName.PARSE],
        )
    item2, result2 = await run_next_item(db_sm, pipeline2)
    assert result2 is QueueItemState.DONE
    async with db_sm() as session:
        item = await get_item(session, item2)
    # no unembedded chunk -> no analyze scheduled: steps stay [parse]
    assert item.steps == [StepName.PARSE]
    assert item.analysis_substeps is None
    assert llm2.embedded == []  # the embed sub-step did not run at all
    second_rows = await chunks_of(db_sm, paper_id)
    assert [row.text for row in second_rows] == list(embedded_texts)
    assert all(list(row.embedding or []) == embedded_texts[row.text] for row in second_rows)


async def test_parse_step_scheduling_unit(db_session: AsyncSession) -> None:
    """Direct unit check of the scheduling helper: an item whose steps include analyze is left
    alone (the chained analyze covers the new chunks); one without analyze gets extended."""
    from paperz.contracts.fakes import RecordingEnqueuer, RecordingPublisher
    from paperz.contracts.pipeline import StepContext

    paper = Paper(doi="10.5555/t42-sched", title="Sched", year=2024)
    db_session.add(paper)
    await db_session.flush()
    section = PaperSection(
        paper_id=paper.id, ordinal=0, kind=SectionKind.OTHER, heading=None, text="text"
    )
    db_session.add(section)
    await db_session.flush()
    await store_chunks(
        db_session, paper.id, {0: section.id}, [ChunkDraft(0, 0, "some text here.", 1, 1)]
    )

    # item with steps=[parse]: extended with analyze + [embed]
    item_parse_only = QueueItem(
        paper_id=paper.id,
        kind=QueueItemKind.REPROCESS,
        state=QueueItemState.RUNNING,
        priority=80,
        depth=0,
        start_step=StepName.PARSE,
        steps=[StepName.PARSE],
    )
    db_session.add(item_parse_only)
    await db_session.flush()
    ctx = StepContext(
        paper_id=paper.id,
        queue_item_id=item_parse_only.id,
        kind=QueueItemKind.REPROCESS,
        depth=0,
        exploration_run_id=None,
        session=db_session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )
    step = ParseStep(grobid=FakeGrobidClient(), blob_store=InMemoryBlobStore())
    n = await step._schedule_embed_for_unembedded_chunks(ctx, paper)
    assert n == 1
    await db_session.refresh(item_parse_only)
    assert StepName.ANALYZE in (item_parse_only.steps or [])
    assert item_parse_only.analysis_substeps == [AnalysisSubstepName.EMBED]

    # item with steps=None (normal run: analyze chains anyway): not touched
    paper2 = Paper(doi="10.5555/t42-sched-2", title="Sched 2", year=2024)
    db_session.add(paper2)
    await db_session.flush()
    section2 = PaperSection(
        paper_id=paper2.id, ordinal=0, kind=SectionKind.OTHER, heading=None, text="text"
    )
    db_session.add(section2)
    await db_session.flush()
    await store_chunks(
        db_session, paper2.id, {0: section2.id}, [ChunkDraft(0, 0, "some text here.", 1, 1)]
    )
    item_all = QueueItem(
        paper_id=paper2.id,
        kind=QueueItemKind.PROCESS,
        state=QueueItemState.RUNNING,
        priority=10,
        depth=0,
        steps=None,
    )
    db_session.add(item_all)
    await db_session.flush()
    ctx_all = StepContext(
        paper_id=paper2.id,
        queue_item_id=item_all.id,
        kind=QueueItemKind.PROCESS,
        depth=0,
        exploration_run_id=None,
        session=db_session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )
    n2 = await step._schedule_embed_for_unembedded_chunks(ctx_all, paper2)
    assert n2 == 1  # chunks are still unembedded, but nothing was scheduled:
    await db_session.refresh(item_all)
    assert item_all.steps is None and item_all.analysis_substeps is None

    # no queue item at all (direct step call in other tests): no crash, count returned
    ctx_none = StepContext(
        paper_id=paper.id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=0,
        exploration_run_id=None,
        session=db_session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )
    assert await step._schedule_embed_for_unembedded_chunks(ctx_none, paper) == 1

    # all chunks embedded: nothing to schedule
    rows = (
        (await db_session.execute(select(Chunk).where(Chunk.paper_id == paper.id))).scalars().all()
    )
    for row in rows:
        row.embedding = vec()
        row.embedding_model = "mistral-embed"
    await db_session.flush()
    assert await step._schedule_embed_for_unembedded_chunks(ctx, paper) == 0
