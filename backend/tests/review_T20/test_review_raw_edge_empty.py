"""Review tests (T20): an existing unresolved (raw) citation edge with an empty/NULL
``raw_reference`` must not swallow every unmatched titled GROBID reference.

``_match_raw_edge`` computes ``hay = normalize_title(raw)`` and then tests
``wanted in hay or hay in wanted``. For an empty raw string ``hay == ""`` and ``"" in wanted`` is
always True, so ANY reference with a title of >= 8 normalized chars "matches" the first empty raw
edge: its mentions are merged into that unrelated edge and no new raw citation is created.

Expected to FAIL against the current implementation; guarding on a non-empty ``hay`` (and a
non-empty ``wanted``) makes them pass.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SectionKind
from paperz.contracts.parsing import CitationMention, ParsedDocument, ParsedReference, ParsedSection
from paperz.models.papers import Citation, Paper
from paperz.pipeline.references import ReferenceMatchStats, apply_grobid_references

pytestmark = pytest.mark.db


async def _run(
    db_session: AsyncSession, raw_reference: str | None
) -> tuple[ReferenceMatchStats, list[Citation]]:
    citing = Paper(doi="10.5555/t20-citing3", title="The citing paper", year=2024)
    db_session.add(citing)
    await db_session.flush()
    db_session.add(
        Citation(
            citing_id=citing.id,
            cited_id=None,
            raw_reference=raw_reference,
            sources=["crossref"],
            contexts={},
        )
    )
    await db_session.flush()
    doc = ParsedDocument(
        title="Citing",
        sections=[ParsedSection(ordinal=0, kind=SectionKind.ABSTRACT, text="Abstract.")],
        references=[
            ParsedReference(key="b0", title="A perfectly reasonable study title", year=2020)
        ],
        mentions=[
            CitationMention(
                reference_key="b0",
                sentence="Prior work did this.",
                section_kind=SectionKind.INTRO,
                page=1,
            )
        ],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=doc, depth=0)
    edges = list(
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    return stats, edges


async def test_empty_raw_reference_edge_does_not_swallow_titled_refs(
    db_session: AsyncSession,
) -> None:
    stats, edges = await _run(db_session, raw_reference="")
    # A new raw citation must be created for the GROBID reference...
    assert stats.raw_edges_created == 1
    assert len(edges) == 2
    # ...and the pre-existing empty edge must not have been "matched" (no grobid source/mentions).
    empty_edge = next(e for e in edges if not e.raw_reference)
    assert "grobid" not in (empty_edge.sources or [])


async def test_null_raw_reference_edge_does_not_swallow_titled_refs(
    db_session: AsyncSession,
) -> None:
    stats, edges = await _run(db_session, raw_reference=None)
    assert stats.raw_edges_created == 1
    assert len(edges) == 2
    null_edge = next(e for e in edges if e.raw_reference is None)
    assert "grobid" not in (null_edge.sources or [])
