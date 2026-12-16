"""Tests for the figure writing of the ``parse`` pipeline step (sprint 7, lane F1).

The step **replaces** a paper's ``paper_figures`` rows with ``ParsedDocument.figures`` in the
same transaction as its sections (idempotent re-parse), using the shared
:func:`paperz.pipeline.steps.parse.replace_figures`. The setup is the parse step's own
(``tests.test_steps_parse``): recorded GROBID TEI via ``FakeGrobidClient``, in-memory blob
store, rolled-back ``db_session``.
"""

import uuid

import pytest
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.blobstore import sha256_hex
from paperz.contracts.fakes import FakeGrobidClient, InMemoryBlobStore
from paperz.contracts.parsing import GrobidUnavailable, ParsedFigure
from paperz.models.figures import PaperFigure
from paperz.parsing.tei import parse_tei
from paperz.pipeline.steps.parse import replace_figures
from tests.grobid_fixture_support import load_tei
from tests.test_steps_parse import (
    BERT,
    BIORXIV,
    make_ctx,
    make_step,
    pdf_bytes,
    rows,
    seed_paper_with_pdf,
)

pytestmark = pytest.mark.db


def _tuples(figures: list[PaperFigure]) -> list[tuple[object, ...]]:
    return sorted((f.ordinal, f.kind, f.label, f.caption, f.page, f.bbox) for f in figures)


def _expected_tuples(parsed: list[ParsedFigure]) -> list[tuple[object, ...]]:
    """The tuples the parse step must store for ``parsed`` figures."""
    return sorted(
        (
            f.ordinal,
            f.kind,
            f.label,
            f.caption,
            f.page,
            f.bbox.model_dump() if f.bbox is not None else None,
        )
        for f in parsed
    )


async def test_parse_step_writes_figures_matching_the_parsed_document(
    db_session: AsyncSession,
) -> None:
    tei = load_tei(BERT)
    parsed = parse_tei(tei)
    assert parsed.figures, "the BERT fixture has figures and tables"
    pdf = pdf_bytes("figures")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): tei})

    await make_step(store, grobid).run(make_ctx(db_session, paper.id))

    stored = await rows(db_session, PaperFigure, paper.id)
    assert len(stored) == len(parsed.figures)
    by_ordinal = {f.ordinal: f for f in stored}
    for pf in parsed.figures:
        row = by_ordinal[pf.ordinal]
        assert row.kind == pf.kind
        assert row.label == pf.label
        assert row.caption == pf.caption
        assert row.page == pf.page
        assert row.bbox == (pf.bbox.model_dump() if pf.bbox is not None else None)


async def test_reparse_replaces_figures_idempotently(db_session: AsyncSession) -> None:
    """Re-parse with the same TEI: the same rows (idempotent); re-parse with a TEI that has
    FEWER figures: the old rows are replaced (not appended) — an upsert without the delete
    would leave 18 + 8 rows here."""
    pdf = pdf_bytes("reparse-fig")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    # first a TEI with many figures (bioRxiv: 18), then one with fewer (BERT: 8)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): load_tei(BIORXIV)})
    step = make_step(store, grobid)
    await step.run(make_ctx(db_session, paper.id))
    biorxiv_figures = parse_tei(load_tei(BIORXIV)).figures
    assert len(biorxiv_figures) > len(parse_tei(load_tei(BERT)).figures)
    first = _tuples(await rows(db_session, PaperFigure, paper.id))
    assert len(first) == len(biorxiv_figures)
    assert first == _expected_tuples(biorxiv_figures)

    # same TEI again: identical rows (re-parse is idempotent)
    await step.run(make_ctx(db_session, paper.id))
    assert _tuples(await rows(db_session, PaperFigure, paper.id)) == first

    # a different TEI with fewer figures: exactly its rows remain, in full
    grobid2 = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): load_tei(BERT)})
    await make_step(store, grobid2).run(make_ctx(db_session, paper.id))
    bert_figures = parse_tei(load_tei(BERT)).figures
    second = _tuples(await rows(db_session, PaperFigure, paper.id))
    assert len(second) == len(bert_figures), "the 18 bioRxiv figures must be gone, not kept"
    assert second == _expected_tuples(bert_figures)


async def test_a_deferred_parse_leaves_the_existing_figures_untouched(
    db_session: AsyncSession,
) -> None:
    """When GROBID is unavailable the step defers before writing anything: the paper's existing
    figures stay (the replace happens only after a successful parse, in the same transaction)."""
    pdf = pdf_bytes("unavail-fig")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): load_tei(BERT)})
    await make_step(store, grobid).run(make_ctx(db_session, paper.id))
    before = _tuples(await rows(db_session, PaperFigure, paper.id))
    assert before

    grobid.unavailable = 1
    with pytest.raises(GrobidUnavailable):
        await make_step(store, grobid).run(make_ctx(db_session, paper.id))
    assert _tuples(await rows(db_session, PaperFigure, paper.id)) == before


async def test_replace_figures_replaces_the_whole_set(db_session: AsyncSession) -> None:
    """``replace_figures`` alone (the backfill's path): delete + insert, unique (paper, ordinal)."""
    pdf = pdf_bytes("replace")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    parsed = parse_tei(load_tei(BERT))

    n = await replace_figures(db_session, paper.id, parsed.figures[:3])
    assert n == 3
    assert len(await rows(db_session, PaperFigure, paper.id)) == 3
    await replace_figures(db_session, paper.id, parsed.figures)
    stored = await rows(db_session, PaperFigure, paper.id)
    assert len(stored) == len(parsed.figures)
    # re-replacing with the same set changes nothing content-wise
    await replace_figures(db_session, paper.id, parsed.figures)
    assert _tuples(await rows(db_session, PaperFigure, paper.id)) == _tuples(stored)
    # replacing with a SMALLER set deletes the rest (an upsert without the delete would keep 8)
    await replace_figures(db_session, paper.id, parsed.figures[:2])
    after = await rows(db_session, PaperFigure, paper.id)
    assert _tuples(after) == _expected_tuples(parsed.figures[:2])

    # the unique constraint on (paper_id, ordinal) is enforced by the schema (checked in its
    # own savepoint, so the rollback does not undo the replaces above)
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                PaperFigure(paper_id=paper.id, ordinal=parsed.figures[0].ordinal, kind="figure")
            )
    # a figure row of another paper does not collide
    from tests.test_reference_resolution import make_citing

    other = await make_citing(db_session, doi=f"10.5555/{uuid.uuid4().hex[:8]}")
    await replace_figures(db_session, other.id, parsed.figures[:1])
    assert len(await rows(db_session, PaperFigure, other.id)) == 1
    assert len(await rows(db_session, PaperFigure, paper.id)) == 2  # still the [:2] set above


async def test_deleting_the_paper_cascades_its_figures(db_session: AsyncSession) -> None:
    from paperz.models.papers import Paper

    pdf = pdf_bytes("cascade")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): load_tei(BERT)})
    await make_step(store, grobid).run(make_ctx(db_session, paper.id))
    assert await rows(db_session, PaperFigure, paper.id)
    await db_session.execute(delete(Paper).where(Paper.id == paper.id))
    await db_session.flush()
    assert await rows(db_session, PaperFigure, paper.id) == []
