"""Adversarial review tests (T4b): merge_papers must NOT collapse unresolved citation rows.

``citations`` has ``unique(citing_id, cited_id)`` **only where cited_id IS NOT NULL**
(``uq_citations_citing_cited`` is a partial index); the model docstring says several
unresolved (``cited_id IS NULL``) raw references per citing paper are allowed. The
(citing, cited) de-duplication in ``merge_papers`` must therefore only apply to resolved
edges; unresolved rows are distinct references and must all be repointed to ``keep``
with their ``raw_reference`` intact.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.models.papers import Citation, Paper
from paperz.pipeline.upsert import merge_papers


@pytest.mark.db
async def test_merge_preserves_all_unresolved_raw_references(db_session: AsyncSession) -> None:
    keep = Paper(title="Keep paper")
    drop = Paper(title="Drop paper")
    db_session.add_all([keep, drop])
    await db_session.flush()
    # keep has TWO unresolved references of its own; drop has one more.
    db_session.add(Citation(citing_id=keep.id, cited_id=None, raw_reference="raw ref 1"))
    db_session.add(Citation(citing_id=keep.id, cited_id=None, raw_reference="raw ref 2"))
    db_session.add(Citation(citing_id=drop.id, cited_id=None, raw_reference="raw ref 3"))
    await db_session.flush()

    await merge_papers(db_session, keep=keep.id, drop=drop.id)

    rows = (
        (await db_session.execute(select(Citation).where(Citation.cited_id.is_(None))))
        .scalars()
        .all()
    )
    raws = sorted(r.raw_reference or "" for r in rows)
    # All three unresolved references must survive, now citing keep.
    assert raws == ["raw ref 1", "raw ref 2", "raw ref 3"]
    assert all(r.citing_id == keep.id for r in rows)


@pytest.mark.db
async def test_merge_dedups_only_resolved_edges(db_session: AsyncSession) -> None:
    """Resolved edges ARE deduplicated per (citing, cited); this must keep working."""
    keep = Paper(title="Keep paper")
    drop = Paper(title="Drop paper")
    other = Paper(title="Other paper")
    db_session.add_all([keep, drop, other])
    await db_session.flush()
    db_session.add(Citation(citing_id=keep.id, cited_id=other.id, sources=["s2"]))
    db_session.add(Citation(citing_id=drop.id, cited_id=other.id, sources=["crossref"]))
    await db_session.flush()

    await merge_papers(db_session, keep=keep.id, drop=drop.id)

    rows = (
        (await db_session.execute(select(Citation).where(Citation.cited_id == other.id)))
        .scalars()
        .all()
    )
    assert len(rows) == 1
    assert rows[0].citing_id == keep.id
    assert set(rows[0].sources) == {"s2", "crossref"}
