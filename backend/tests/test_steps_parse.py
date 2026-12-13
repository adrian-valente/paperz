"""Tests for the ``parse`` pipeline step (``paperz.pipeline.steps.parse``; design §5/§6.4).

The step runs against the rolled-back ``db_session`` with the recorded GROBID TEI fixtures
(``tests/fixtures/grobid/``) served by ``contracts.fakes.FakeGrobidClient`` keyed by the test
PDF's sha256, and the in-memory blob store. Database state is seeded the way the resolve step
(S2) would leave it: a paper with a stored PDF artifact and existing ``citations`` rows.

Verified: TEI blob + ``paper_texts``, replaced ``paper_sections``/``chunks`` (with ``tsv``,
NULL embeddings, page ranges), contexts merged onto existing S2 citations, new citations
(stubs via dedup/upsert, raw references) from GROBID-only references, regex artifacts (the
bioRxiv fixture's data-availability section carries ``GSE147492``), idempotent re-parse, the
published-PDF preference, and the error mapping (no PDF / ``GrobidRejected`` / unparseable TEI
→ permanent; ``GrobidUnavailable`` → propagates; ``GrobidServerError`` → propagates).
No live GROBID, no network.
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.blobstore import sha256_hex
from paperz.contracts.domain import ArtifactKind, PaperStatus, PdfStatus, QueueItemKind, SourceName
from paperz.contracts.fakes import (
    FakeGrobidClient,
    InMemoryBlobStore,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.parsing import GrobidResult, GrobidUnavailable, ParsedDocument
from paperz.contracts.pipeline import StepContext, StepName, StepResult
from paperz.models.analysis import Chunk, PaperSection, PaperText
from paperz.models.papers import Artifact, Citation, Paper
from paperz.parsing.client import GrobidServerError
from paperz.parsing.tei import parse_tei
from paperz.pipeline.base import PermanentStepError
from paperz.pipeline.steps.parse import (
    PARSED_ABSTRACT_MIN_CHARS,
    TEI_NAMESPACE,
    ParseStep,
    fill_abstract_from_parse,
    select_pdf_artifact,
)
from tests.grobid_fixture_support import load_tei

pytestmark = pytest.mark.db


# Plausible PDF bytes (above the 10 KB validation minimum), distinct per test via a salt.
def pdf_bytes(salt: str = "") -> bytes:
    return b"%PDF-1.4\n" + (f"% fake pdf body {salt}\n".encode() + b"x" * 1024) * 10


BIORXIV = "biorxiv_2020_notch_tlr_monocytes"
BERT = "acl_n19_1423_bert"  # the ACL Anthology (CC BY) copy; the arXiv original is private

BERT_REPARSE_PARAMS = [
    pytest.param("acl_n19_1423_bert", id="acl_n19_1423_bert"),
    pytest.param(
        "bert_arxiv_1810.04805",
        id="bert_arxiv_1810.04805 [private]",
        marks=pytest.mark.private_fixtures,
    ),
]


def make_ctx(session: AsyncSession, paper_id: uuid.UUID) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        session=session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )


async def seed_paper_with_pdf(
    session: AsyncSession,
    store: InMemoryBlobStore,
    *,
    pdf: bytes | None = None,
    source: SourceName = SourceName.S2,
    doi: str = "10.5555/t20-parse",
    pdf_status: PdfStatus = PdfStatus.FOUND,
) -> tuple[Paper, Artifact | None]:
    paper = Paper(doi=doi, s2_id=f"{7:040x}", title="Parse me", year=2024, pdf_status=pdf_status)
    session.add(paper)
    await session.flush()
    if pdf is None:
        return paper, None
    blob = await store.put(pdf, namespace="pdf", ext="pdf")
    artifact = Artifact(
        paper_id=paper.id,
        kind=ArtifactKind.PDF,
        url=f"https://pdf.example/{doi}.pdf",
        storage_key=blob.key,
        sha256=blob.sha256,
        mime="application/pdf",
        source=source,
    )
    session.add(artifact)
    await session.flush()
    return paper, artifact


def make_step(store: InMemoryBlobStore, grobid: FakeGrobidClient) -> ParseStep:
    return ParseStep(grobid=grobid, blob_store=store)


async def rows[T](session: AsyncSession, model: type[T], paper_id: uuid.UUID) -> list[T]:
    stmt = select(model).where(model.paper_id == paper_id)  # type: ignore[attr-defined]
    return list((await session.execute(stmt)).scalars().all())


# --- happy path with a recorded fixture -----------------------------------------------------------


async def test_parse_stores_tei_sections_chunks_and_merges_citations(
    db_session: AsyncSession,
) -> None:
    tei = load_tei(BIORXIV)
    parsed: ParsedDocument = parse_tei(tei)
    pdf = pdf_bytes("main")
    store = InMemoryBlobStore()
    paper, _artifact = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): tei})

    # Seed what S2/resolve left behind: a resolved citation to a paper whose DOI is the first
    # reference of the fixture, with legacy dict-shaped contexts.
    ref_with_doi = next(
        r
        for r in parsed.references
        if r.doi and any(m.reference_key == r.key for m in parsed.mentions)
    )
    cited = Paper(doi=ref_with_doi.doi, title=ref_with_doi.title, year=ref_with_doi.year)
    db_session.add(cited)
    await db_session.flush()
    s2_edge = Citation(
        citing_id=paper.id,
        cited_id=cited.id,
        sources=["s2"],
        contexts={"s2": {"contexts": ["S2 says hi."], "intents": ["background"]}},
    )
    db_session.add(s2_edge)
    await db_session.flush()

    result = await make_step(store, grobid).run(make_ctx(db_session, paper.id))
    assert result == StepResult.proceed()
    assert grobid.calls == [sha256_hex(pdf)]

    # paper_texts + the TEI blob in the store under the tei namespace.
    text_row = (
        await db_session.execute(select(PaperText).where(PaperText.paper_id == paper.id))
    ).scalar_one()
    assert text_row.grobid_version == "0.9.1" and text_row.parsed_at is not None
    tei_key = text_row.tei_storage_key
    assert tei_key is not None and tei_key.startswith(f"{TEI_NAMESPACE}/")
    assert (await store.get(tei_key)).decode() == tei

    # sections replaced, matching the parsed document.
    sections = await rows(db_session, PaperSection, paper.id)
    assert len(sections) == len(parsed.sections)
    by_ordinal = {s.ordinal: s for s in sections}
    for ps in parsed.sections:
        row = by_ordinal[ps.ordinal]
        assert row.kind == ps.kind and row.text == ps.text and row.page_from == ps.page_from
    kinds = {s.kind for s in sections}
    assert any(k.value == "data_availability" for k in kinds)

    # chunks: section-respecting, tsv filled, embeddings NULL, page ranges set.
    chunks = await rows(db_session, Chunk, paper.id)
    assert len(chunks) > 1
    assert [c.ordinal for c in sorted(chunks, key=lambda c: c.ordinal)] == list(range(len(chunks)))
    section_texts = {s.ordinal: s.text for s in sections}
    for chunk in chunks:
        assert chunk.tsv is not None
        assert chunk.embedding is None and chunk.embedding_model is None
        assert chunk.text in section_texts[by_ordinal_inv(by_ordinal, chunk.section_id)]
        assert chunk.page_from is not None and chunk.page_to is not None
        assert chunk.page_from <= chunk.page_to

    # the S2 citation got the GROBID mentions merged, keeping its S2 context.
    await db_session.refresh(s2_edge)
    assert set(s2_edge.sources) == {"s2", "grobid"}
    elements = s2_edge.contexts
    assert isinstance(elements, list)
    sentences = [e["sentence"] for e in elements]
    assert "S2 says hi." in sentences
    grobid_mentions = [m for m in parsed.mentions if m.reference_key == ref_with_doi.key]
    assert grobid_mentions
    for m in grobid_mentions:
        assert m.sentence in sentences
    assert all(e["source"] == "grobid" for e in elements if e["sentence"] != "S2 says hi.")

    # GROBID-only references became citations: stubs (with ids) and raw references (without).
    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    # the S2 edge was merged, not duplicated
    assert len([e for e in edges if e.cited_id == cited.id]) == 1
    stubs = [e for e in edges if e.cited_id is not None and e.cited_id != cited.id]
    raw_edges = [e for e in edges if e.cited_id is None]
    assert stubs, "references with a DOI should have become edges to stub papers"
    for e in stubs:
        stub = await db_session.get(Paper, e.cited_id)
        assert (
            stub is not None
            and stub.discovered_from == paper.id
            and stub.status == PaperStatus.UNPROCESSED
        )
        assert "grobid" in e.sources
    assert raw_edges, "references without ids should become raw citations"

    # regex artifacts: the fixture's data availability section deposits GSE147492.
    artifacts = (
        (
            await db_session.execute(
                select(Artifact).where(
                    Artifact.paper_id == paper.id, Artifact.source == SourceName.REGEX_EXTRACTED
                )
            )
        )
        .scalars()
        .all()
    )
    by_url = {a.url: a for a in artifacts}
    assert "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE147492" in by_url
    gse = by_url["https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE147492"]
    assert gse.kind == ArtifactKind.DATASET
    assert gse.label is not None
    assert "data_availability" in gse.label and "GSE147492" in gse.label


def by_ordinal_inv(by_ordinal: dict[int, PaperSection], section_id: uuid.UUID | None) -> int:
    for ordinal, row in by_ordinal.items():
        if row.id == section_id:
            return ordinal
    raise AssertionError(f"chunk points at unknown section {section_id}")


async def test_parse_fills_a_missing_abstract(db_session: AsyncSession) -> None:
    tei = load_tei(BIORXIV)
    parsed = parse_tei(tei)
    assert parsed.abstract is not None and len(parsed.abstract) >= PARSED_ABSTRACT_MIN_CHARS
    pdf = pdf_bytes("main")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    assert paper.abstract is None
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): tei})
    await make_step(store, grobid).run(make_ctx(db_session, paper.id))
    await db_session.refresh(paper)
    assert paper.abstract == parsed.abstract.strip()
    assert (paper.field_sources or {})["abstract"] == SourceName.REGEX_EXTRACTED


async def test_parse_keeps_an_existing_abstract(db_session: AsyncSession) -> None:
    tei = load_tei(BIORXIV)
    pdf = pdf_bytes("main")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    paper.abstract = "The catalogue abstract."
    paper.field_sources = {"abstract": SourceName.S2}
    await db_session.flush()
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): tei})
    await make_step(store, grobid).run(make_ctx(db_session, paper.id))
    await db_session.refresh(paper)
    assert paper.abstract == "The catalogue abstract."
    assert (paper.field_sources or {})["abstract"] == SourceName.S2


def test_fill_abstract_from_parse_ignores_fragments() -> None:
    paper = Paper(title="No abstract yet")
    assert fill_abstract_from_parse(paper, "Abstract") is False
    assert fill_abstract_from_parse(paper, None) is False
    assert paper.abstract is None
    assert fill_abstract_from_parse(paper, "  " + "x" * PARSED_ABSTRACT_MIN_CHARS + "  ") is True
    assert paper.abstract == "x" * PARSED_ABSTRACT_MIN_CHARS


@pytest.mark.parametrize("tei_name", BERT_REPARSE_PARAMS)
async def test_reparse_is_idempotent(db_session: AsyncSession, tei_name: str) -> None:
    tei = load_tei(tei_name)
    pdf = pdf_bytes("reparse")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): tei})
    step = make_step(store, grobid)

    await step.run(make_ctx(db_session, paper.id))
    counts1 = (
        len(await rows(db_session, PaperSection, paper.id)),
        len(await rows(db_session, Chunk, paper.id)),
        len(
            (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
            .scalars()
            .all()
        ),
        len(
            (
                await db_session.execute(
                    select(Artifact).where(
                        Artifact.paper_id == paper.id, Artifact.source == SourceName.REGEX_EXTRACTED
                    )
                )
            )
            .scalars()
            .all()
        ),
    )
    await step.run(make_ctx(db_session, paper.id))
    counts2 = (
        len(await rows(db_session, PaperSection, paper.id)),
        len(await rows(db_session, Chunk, paper.id)),
        len(
            (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
            .scalars()
            .all()
        ),
        len(
            (
                await db_session.execute(
                    select(Artifact).where(
                        Artifact.paper_id == paper.id, Artifact.source == SourceName.REGEX_EXTRACTED
                    )
                )
            )
            .scalars()
            .all()
        ),
    )
    assert counts1 == counts2
    assert counts1[0] > 0 and counts1[1] > 0 and counts1[2] > 0
    # contexts are deduplicated by sentence: no element repeats.
    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    for edge in edges:
        if isinstance(edge.contexts, list):
            sentences = [e["sentence"] for e in edge.contexts if isinstance(e, dict)]
            assert len(sentences) == len(set(sentences))
    # the paper_texts row was upserted, not duplicated
    assert (
        len(
            (await db_session.execute(select(PaperText).where(PaperText.paper_id == paper.id)))
            .scalars()
            .all()
        )
        == 1
    )


async def test_prefers_the_published_pdf_over_the_preprint_copy(db_session: AsyncSession) -> None:
    preprint_pdf = pdf_bytes("preprint")
    published_pdf = pdf_bytes("published")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(
        db_session, store, pdf=preprint_pdf, source=SourceName.ARXIV, doi="10.5555/t20-pref"
    )
    published_blob = await store.put(published_pdf, namespace="pdf", ext="pdf")
    db_session.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.PDF,
            url="https://publisher.example/p.pdf",
            storage_key=published_blob.key,
            sha256=published_blob.sha256,
            mime="application/pdf",
            source=SourceName.UNPAYWALL,
        )
    )
    await db_session.flush()

    chosen = await select_pdf_artifact(db_session, paper.id)
    assert chosen is not None and chosen.sha256 == published_blob.sha256

    grobid = FakeGrobidClient(
        tei_by_sha256={
            sha256_hex(published_pdf): load_tei(BERT),
            sha256_hex(preprint_pdf): load_tei(BIORXIV),
        }
    )
    await make_step(store, grobid).run(make_ctx(db_session, paper.id))
    assert grobid.calls == [sha256_hex(published_pdf)]  # only the published PDF was sent


# --- error mapping --------------------------------------------------------------------------------


async def test_no_stored_pdf_is_a_permanent_failure(db_session: AsyncSession) -> None:
    paper, _ = await seed_paper_with_pdf(
        db_session, InMemoryBlobStore(), pdf=None, pdf_status=PdfStatus.UNKNOWN
    )
    step = make_step(InMemoryBlobStore(), FakeGrobidClient(default_tei=load_tei(BERT)))
    with pytest.raises(PermanentStepError, match="without a stored PDF"):
        await step.run(make_ctx(db_session, paper.id))


async def test_missing_blob_is_a_permanent_failure(db_session: AsyncSession) -> None:
    store = InMemoryBlobStore()
    paper, artifact = await seed_paper_with_pdf(db_session, store, pdf=pdf_bytes("gone"))
    assert artifact is not None and artifact.storage_key is not None
    await store.delete(artifact.storage_key)
    step = make_step(store, FakeGrobidClient(default_tei=load_tei(BERT)))
    with pytest.raises(PermanentStepError, match="missing from the blob store"):
        await step.run(make_ctx(db_session, paper.id))


async def test_grobid_rejected_is_a_permanent_failure(db_session: AsyncSession) -> None:
    pdf = pdf_bytes("rejected")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    grobid = FakeGrobidClient(default_tei=load_tei(BERT))
    grobid.rejected.add(sha256_hex(pdf))
    with pytest.raises(PermanentStepError, match="GROBID cannot parse"):
        await make_step(store, grobid).run(make_ctx(db_session, paper.id))


async def test_grobid_unavailable_propagates_for_defer(db_session: AsyncSession) -> None:
    pdf = pdf_bytes("unavail")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): load_tei(BERT)})
    grobid.unavailable = 1
    with pytest.raises(GrobidUnavailable):
        await make_step(store, grobid).run(make_ctx(db_session, paper.id))
    # nothing was stored
    assert (
        await db_session.execute(select(PaperText).where(PaperText.paper_id == paper.id))
    ).scalar_one_or_none() is None


async def test_grobid_server_error_propagates_for_attempts(db_session: AsyncSession) -> None:
    pdf = pdf_bytes("servererr")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)

    class ServerErrorGrobid(FakeGrobidClient):
        async def process_fulltext(self, pdf: bytes) -> GrobidResult:
            raise GrobidServerError("HTTP 500 persists")

    with pytest.raises(GrobidServerError):
        await make_step(
            store, ServerErrorGrobid(tei_by_sha256={sha256_hex(pdf): load_tei(BERT)})
        ).run(make_ctx(db_session, paper.id))


async def test_unparseable_tei_is_a_permanent_failure(db_session: AsyncSession) -> None:
    pdf = pdf_bytes("badxml")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): "<this is not xml"})
    with pytest.raises(PermanentStepError, match="unparseable TEI"):
        await make_step(store, grobid).run(make_ctx(db_session, paper.id))


async def test_step_name() -> None:
    assert (
        ParseStep(grobid=FakeGrobidClient(), blob_store=InMemoryBlobStore()).name == StepName.PARSE
    )
