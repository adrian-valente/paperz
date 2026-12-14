"""Tests for the structured fields stored on raw (unresolved) citations —
``citations.raw_title`` / ``raw_year`` / ``raw_authors`` / ``raw_venue`` / ``raw_url``.

- a GROBID reference that stays raw stores its parsed fields
 (:func:`paperz.pipeline.references.apply_grobid_references`), and updates an existing raw edge
 it matches (by raw string or title containment);
- an id-less S2 reference stores title / year / authors (the resolve step's id-less branch);
- :func:`paperz.pipeline.reference_resolution.stage_raw_references` keeps the fields of a raw
 citation that stays raw and fills the still-NULL ones from the raw string / parsed document.

db tests; no network, no real LLM (the resolve step runs against the contract fake).
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, QueueItemKind, SectionKind, SourceName
from paperz.contracts.fakes import FakeSourceClient, RecordingEnqueuer, RecordingPublisher
from paperz.contracts.parsing import ParsedDocument, ParsedReference, ParsedSection
from paperz.contracts.pipeline import StepContext, StepResult
from paperz.contracts.sources import ExternalIds, SourceAuthor, SourcePaper, SourceRef
from paperz.core.settings import Settings
from paperz.models.papers import Author, Citation, Paper, PaperAuthor
from paperz.pipeline.reference_resolution import stage_raw_references
from paperz.pipeline.references import apply_grobid_references
from paperz.pipeline.steps.resolve import ResolveStep

pytestmark = pytest.mark.db

CLIP_RAW = (
    "Alec Radford, Jong Wook Kim, Ilya Sutskever. "
    "Learning transferable visual models from natural language supervision. (2021). "
    "International Conference on Machine Learning (ICML)"
)
CLIP_TITLE = "Learning transferable visual models from natural language supervision"


async def _citing(session: AsyncSession) -> Paper:
    paper = Paper(doi="10.5555/r1-citing", s2_id=f"{7:040x}", title="The citing paper", year=2024)
    session.add(paper)
    await session.flush()
    return paper


async def _edges_of(session: AsyncSession, citing_id: uuid.UUID) -> list[Citation]:
    return list(
        (await session.execute(select(Citation).where(Citation.citing_id == citing_id)))
        .scalars()
        .all()
    )


def _doc(references: list[ParsedReference]) -> ParsedDocument:
    return ParsedDocument(
        title="Citing",
        sections=[ParsedSection(ordinal=0, kind=SectionKind.ABSTRACT, text="Abstract.")],
        references=references,
        mentions=[],
    )


# --- GROBID raw references ---------------------------------------------------------


async def test_grobid_raw_reference_stores_structured_fields(db_session: AsyncSession) -> None:
    citing = await _citing(db_session)
    ref = ParsedReference(
        key="b0",
        raw=CLIP_RAW,
        title=CLIP_TITLE,
        authors=["Alec Radford", "Jong Wook Kim", "Ilya Sutskever"],
        year=2021,
        venue="International Conference on Machine Learning (ICML)",
        url="https://openreview.net/forum?id=abc123",
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=_doc([ref]))
    assert stats.raw_edges_created == 1
    (edge,) = await _edges_of(db_session, citing.id)
    assert edge.cited_id is None
    assert edge.raw_reference == CLIP_RAW
    assert edge.raw_title == CLIP_TITLE
    assert edge.raw_year == 2021
    assert edge.raw_authors == "A. Radford, J. W. Kim et al."
    assert edge.raw_venue == "International Conference on Machine Learning (ICML)"
    assert edge.raw_url == "https://openreview.net/forum?id=abc123"


async def test_grobid_raw_reference_without_url_stores_none(db_session: AsyncSession) -> None:
    citing = await _citing(db_session)
    ref = ParsedReference(
        key="b0",
        raw="Qwen3-VL-Emb-2B. Qwen3-VL-Emb-2B",
        title="Qwen3-VL-Emb-2B",
        authors=["A. Author"],
        year=2026,
    )
    await apply_grobid_references(db_session, citing=citing, doc=_doc([ref]))
    (edge,) = await _edges_of(db_session, citing.id)
    assert edge.raw_title == "Qwen3-VL-Emb-2B"
    assert edge.raw_year == 2026
    assert edge.raw_authors == "A. Author"
    assert edge.raw_venue is None
    assert edge.raw_url is None


async def test_grobid_reference_updates_existing_raw_edge_fields(db_session: AsyncSession) -> None:
    """A raw edge stored earlier (e.g. by the resolve step, fields NULL) that a GROBID reference
    matches — by identical raw string, or by title containment in the raw string — gains the
    parsed fields; no second raw edge is created."""
    citing = await _citing(db_session)
    existing = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference=CLIP_RAW,
        sources=["s2"],
        contexts=[],
    )
    db_session.add(existing)
    await db_session.flush()
    assert existing.raw_title is None

    ref = ParsedReference(
        key="b3",
        raw=CLIP_RAW,
        title=CLIP_TITLE,
        authors=["Alec Radford", "Jong Wook Kim"],
        year=2021,
        venue="ICML",
        url="https://openreview.net/forum?id=abc123",
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=_doc([ref]))
    assert stats.matched_edges == 1 and stats.raw_edges_created == 0
    edges = await _edges_of(db_session, citing.id)
    assert len(edges) == 1
    assert edges[0].id == existing.id
    assert edges[0].raw_title == CLIP_TITLE
    assert edges[0].raw_year == 2021
    assert edges[0].raw_authors == "A. Radford, J. W. Kim"
    assert edges[0].raw_venue == "ICML"
    assert edges[0].raw_url == "https://openreview.net/forum?id=abc123"


async def test_grobid_reference_matches_raw_edge_by_title_containment(
    db_session: AsyncSession,
) -> None:
    """The raw string differs (S2's form of the same reference) but contains the GROBID title:
    the match by title containment also fills the fields."""
    citing = await _citing(db_session)
    s2_raw = f"Alec Radford, Jong Wook Kim. {CLIP_TITLE}. (2021)."
    db_session.add(
        Citation(citing_id=citing.id, cited_id=None, raw_reference=s2_raw, sources=["s2"])
    )
    await db_session.flush()
    ref = ParsedReference(
        key="b1",
        title=CLIP_TITLE,
        authors=["Alec Radford"],
        year=2021,
        url="https://doi.org/10.48550/arxiv.2104.08821",
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=_doc([ref]))
    assert stats.matched_edges == 1 and stats.raw_edges_created == 0
    (edge,) = await _edges_of(db_session, citing.id)
    assert edge.raw_reference == s2_raw  # the stored raw string is kept
    assert edge.raw_title == CLIP_TITLE
    assert edge.raw_url == "https://doi.org/10.48550/arxiv.2104.08821"


async def test_resolved_edge_from_grobid_carries_raw_fields_as_fallback(
    db_session: AsyncSession,
) -> None:
    """R6: a GROBID reference that resolves to a library paper creates a resolved edge that also
    carries the reference as written (``raw_*``) as its fallback display — the API prefers the
    cited paper's title, but ``display_title`` falls back to these fields."""
    citing = await _citing(db_session)
    cited = Paper(doi="10.5555/r1-cited", title=CLIP_TITLE, year=2021)
    db_session.add(cited)
    await db_session.flush()
    author = Author(name="Alec Radford")
    db_session.add(author)
    await db_session.flush()
    db_session.add(PaperAuthor(paper_id=cited.id, author_id=author.id, position=0))
    await db_session.flush()
    ref = ParsedReference(key="b0", title=CLIP_TITLE, authors=["Alec Radford"], year=2021)
    stats = await apply_grobid_references(db_session, citing=citing, doc=_doc([ref]))
    assert stats.edges_created == 1
    (edge,) = await _edges_of(db_session, citing.id)
    assert edge.cited_id == cited.id
    # R6: the linked edge keeps the reference as written as fallback display fields
    assert edge.raw_title == CLIP_TITLE and edge.raw_year == 2021


# --- id-less S2 references (resolve step) ------------------------------------------


async def test_resolve_step_stores_fields_on_idless_s2_raw_ref(
    db_session: AsyncSession, settings: Settings
) -> None:
    seed_doi = "10.5555/r1-seed"
    refs = [
        SourceRef(
            ids=ExternalIds(),
            title=CLIP_TITLE,
            year=2021,
            authors=["Alec Radford", "Jong Wook Kim"],
            raw=CLIP_RAW,
        ),
        # id-less junk: still dropped entirely (no raw row, so no fields either)
        SourceRef(
            ids=ExternalIds(),
            title="We provide examples of the pre-training tasks in the following",
            raw="We provide examples of the pre-training tasks in the following",
        ),
    ]
    record = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=seed_doi, s2_id=f"{8:040x}"),
        title="Seed paper",
        authors=[SourceAuthor(name="Seed Author")],
        year=2024,
        references=refs,
    )
    paper = Paper(doi=seed_doi, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    step = ResolveStep(
        clients={SourceName.S2: FakeSourceClient(SourceName.S2, [record])}, settings=settings
    )
    ctx = StepContext(
        paper_id=paper.id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        session=db_session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )
    assert await step.run(ctx) == StepResult.proceed()
    (edge,) = await _edges_of(db_session, paper.id)
    assert edge.cited_id is None
    assert edge.raw_reference == CLIP_RAW
    assert edge.raw_title == CLIP_TITLE
    assert edge.raw_year == 2021
    assert edge.raw_authors == "A. Radford, J. W. Kim"
    # SourceRef carries no venue/URL: those stay NULL.
    assert edge.raw_venue is None and edge.raw_url is None


async def test_resolve_step_merge_keeps_existing_raw_fields(
    db_session: AsyncSession, settings: Settings
) -> None:
    """Re-running resolve on the same raw string merges into the existing raw edge and does not
    clobber fields it already has."""
    seed_doi = "10.5555/r1-seed2"
    raw = "Alex Warstadt. Corpus of linguistic acceptability. (2018)."
    existing = Citation(
        citing_id=None,  # set below once the paper exists
        cited_id=None,
        raw_reference=raw,
        sources=["s2"],
        contexts=[],
        raw_title="Corpus of linguistic acceptability",
        raw_year=2018,
        raw_authors="A. Warstadt",
        raw_url="https://example.org/cola",
    )
    refs = [
        SourceRef(
            ids=ExternalIds(),
            title="Corpus of linguistic acceptability",
            year=2018,
            authors=["Alex Warstadt"],
            raw=raw,
        )
    ]
    record = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=seed_doi, s2_id=f"{9:040x}"),
        title="Seed paper",
        year=2024,
        references=refs,
    )
    paper = Paper(doi=seed_doi, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    existing.citing_id = paper.id
    db_session.add(existing)
    await db_session.flush()

    step = ResolveStep(
        clients={SourceName.S2: FakeSourceClient(SourceName.S2, [record])}, settings=settings
    )
    ctx = StepContext(
        paper_id=paper.id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        session=db_session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )
    assert await step.run(ctx) == StepResult.proceed()
    edges = await _edges_of(db_session, paper.id)
    assert len(edges) == 1
    assert edges[0].id == existing.id
    # Kept, not overwritten (and not cleared).
    assert edges[0].raw_title == "Corpus of linguistic acceptability"
    assert edges[0].raw_year == 2018
    assert edges[0].raw_authors == "A. Warstadt"
    assert edges[0].raw_url == "https://example.org/cola"


# --- the resolution pass keeps the fields of raw citations --------------------------


async def test_resolution_pass_fills_fields_of_raw_edges_that_stay_raw(
    db_session: AsyncSession,
) -> None:
    """With no source clients the pass cannot resolve anything; the raw edges stay raw and gain
    title/year/authors parsed from their raw string (the same parser the API's read-time
    fallback uses)."""
    citing = await _citing(db_session)
    edge = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference=CLIP_RAW,
        sources=["s2"],
        contexts=[],
    )
    db_session.add(edge)
    await db_session.flush()

    stats = await stage_raw_references(db_session, citing=citing, clients={})
    assert stats.pending == 1
    assert stats.resolved == 0
    await db_session.refresh(edge)
    assert edge.cited_id is None
    assert edge.raw_title == CLIP_TITLE
    assert edge.raw_year == 2021
    assert edge.raw_authors == "A. Radford"


async def test_resolution_pass_keeps_existing_fields_and_uses_parsed_doc(
    db_session: AsyncSession,
) -> None:
    """Fields already stored are kept (not overwritten); with the parsed document available, the
    pass takes the precise title/year/first author from the matching GROBID reference."""
    citing = await _citing(db_session)
    edge = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference=CLIP_RAW,
        sources=["grobid"],
        contexts=[],
        raw_title="A title set by an earlier parse",
    )
    db_session.add(edge)
    await db_session.flush()

    doc = _doc(
        [
            ParsedReference(
                key="b0",
                raw=CLIP_RAW,
                title=CLIP_TITLE,
                authors=["Alec Radford", "Jong Wook Kim"],
                year=2021,
                venue="ICML",
                url="https://openreview.net/forum?id=abc123",
            )
        ]
    )
    stats = await stage_raw_references(db_session, citing=citing, clients={}, doc=doc)
    assert stats.pending == 1
    await db_session.refresh(edge)
    assert edge.raw_title == "A title set by an earlier parse"  # kept
    assert edge.raw_year == 2021  # filled from the parsed reference
    assert edge.raw_authors == "A. Radford"  # filled from the parsed reference's first author


async def test_resolution_pass_leaves_junk_raw_edge_without_title(db_session: AsyncSession) -> None:
    """A raw edge whose raw string yields no plausible title (a junk fragment) stays raw and
    gets no fabricated title. (An S2-only junk edge would instead be deleted by the pass's
    stored-junk rule — covered by test_reference_resolution.)"""
    citing = await _citing(db_session)
    junk = "We provide examples of the pre-training tasks in the following"
    edge = Citation(
        citing_id=citing.id, cited_id=None, raw_reference=junk, sources=["grobid"], contexts=[]
    )
    db_session.add(edge)
    await db_session.flush()
    stats = await stage_raw_references(db_session, citing=citing, clients={})
    assert stats.not_searchable == 1
    assert stats.junk_removed == 0
    await db_session.refresh(edge)
    assert edge.raw_title is None
    assert edge.raw_year is None


# --- R3: volume / pages on raw edges, the synthesized raw string, and re-parse matching ---------


HUBEL_REF = ParsedReference(
    key="b0",
    title=None,
    authors=["D H Hubel", "T N Wiesel"],
    year=1962,
    venue="J. Physiol.",
    volume="160",
    first_page="106",
    last_page="154",
)


def test_synthesize_raw_reference_appends_volume_and_pages_after_the_venue() -> None:
    from paperz.pipeline.references import synthesize_raw_reference

    assert (
        synthesize_raw_reference(HUBEL_REF)
        == "D H Hubel, T N Wiesel. (1962). J. Physiol. 160, 106\u2013154"
    )
    # volume only / pages only / no venue
    assert (
        synthesize_raw_reference(
            HUBEL_REF.model_copy(update={"first_page": None, "last_page": None})
        )
        == "D H Hubel, T N Wiesel. (1962). J. Physiol. 160"
    )
    assert (
        synthesize_raw_reference(HUBEL_REF.model_copy(update={"volume": None}))
        == "D H Hubel, T N Wiesel. (1962). J. Physiol. 106\u2013154"
    )
    assert (
        synthesize_raw_reference(HUBEL_REF.model_copy(update={"venue": None}))
        == "D H Hubel, T N Wiesel. (1962). 160, 106\u2013154"
    )


async def test_grobid_raw_reference_stores_volume_and_pages(db_session: AsyncSession) -> None:
    citing = await _citing(db_session)
    stats = await apply_grobid_references(db_session, citing=citing, doc=_doc([HUBEL_REF]))
    assert stats.raw_edges_created == 1
    (edge,) = await _edges_of(db_session, citing.id)
    assert edge.cited_id is None
    assert edge.raw_reference == "D H Hubel, T N Wiesel. (1962). J. Physiol. 160, 106\u2013154"
    assert edge.raw_year == 1962 and edge.raw_venue == "J. Physiol."
    assert edge.raw_volume == "160" and edge.raw_first_page == "106" and edge.raw_last_page == "154"


async def test_reparse_matches_existing_titleless_raw_edge_by_citation_key(
    db_session: AsyncSession,
) -> None:
    """A re-parse of the same TEI must not duplicate edges: the edge stored by the previous parse
    has the synthesized raw string *without* the volume/pages tail and NULL detail columns; the
    new parse synthesizes the longer string, so the raw-string match misses — the citation key
    (year + venue + first-author surname, volume/page when both sides have them) matches the
    existing edge, fills the new columns, and creates nothing."""
    citing = await _citing(db_session)
    old_edge = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference="D H Hubel, T N Wiesel. (1962). J. Physiol.",
        sources=["grobid"],
        contexts=[],
        raw_title=None,
        raw_year=1962,
        raw_authors="D. H. Hubel, T. N. Wiesel",
        raw_venue="J. Physiol.",
        # the pre-0024 edge: the detail columns are NULL
        raw_volume=None,
        raw_first_page=None,
        raw_last_page=None,
    )
    db_session.add(old_edge)
    await db_session.flush()

    stats = await apply_grobid_references(db_session, citing=citing, doc=_doc([HUBEL_REF]))
    assert stats.raw_edges_created == 0
    assert stats.matched_edges == 1
    edges = await _edges_of(db_session, citing.id)
    assert len(edges) == 1 and edges[0].id == old_edge.id
    assert edges[0].raw_volume == "160"
    assert edges[0].raw_first_page == "106" and edges[0].raw_last_page == "154"
    # the raw string is not overwritten (the edge keeps its stored raw_reference)
    assert edges[0].raw_reference == "D H Hubel, T N Wiesel. (1962). J. Physiol."


async def test_reparse_does_not_match_a_different_reference_with_same_author_year_venue(
    db_session: AsyncSession,
) -> None:
    """The key match requires volume/first-page equality when both sides carry them: a second
    Hubel 1962 J. Physiol. reference with different pages is a different edge."""
    citing = await _citing(db_session)
    first = HUBEL_REF
    second = HUBEL_REF.model_copy(
        update={"key": "b1", "volume": "161", "first_page": "300", "last_page": "320"}
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=_doc([first, second]))
    assert stats.raw_edges_created == 2
    edges = await _edges_of(db_session, citing.id)
    assert len(edges) == 2
    assert {e.raw_volume for e in edges} == {"160", "161"}
