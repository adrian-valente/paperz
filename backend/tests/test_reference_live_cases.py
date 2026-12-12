"""Regression tests: on real live cases (the fix2 acceptance criteria) and on the public
invented live case.

Papers rehearsed on a copy of the live database exposed the fix2 bugs (lost links, GROBID
fields attached to the wrong S2 edge, non-idempotent apply). Their real inputs — the stored TEI
``listBibl``, S2's cached reference list and the pre-reconciliation citation edges — are the
private eval fixtures
(``tests/fixtures_private/reference_eval/papers/{cmmlu,ancre,deepnet,...}.json``, params marked
``@pytest.mark.private_fixtures``); the invented counterpart is
``tests/fixtures/reference_cases/papers/live_case.json``. These tests seed a paper from a
fixture, run the ``reconcile_refs`` devtool's apply path on it and assert:

- **links kept**: every pre-existing linked (citing, cited) pair survives the apply, except a
 duplicate stub of the same work (the cited paper shares a DOI/arXiv/S2 id with another cited
 paper that stays linked) or an invalid-identifier junk stub;
- **attachments correct**: no linked edge receives a ``raw_title`` that is not essentially its
 cited paper's own title (the fix2 "GROBID fields on the wrong S2 edge" bug — venue/boilerplate
 and caption titles);
- **idempotent**: a second apply changes nothing (zero counts, identical edge/paper snapshot);
- the parse step shares this code path (it calls the same two functions with the same plan).
"""

import inspect
import json
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.contracts.fakes import InMemoryBlobStore, InMemoryCacheRepo
from paperz.contracts.repos import CachedResponse
from paperz.contracts.sources import ExternalIds, SourcePaper
from paperz.core.http import utcnow
from paperz.devtools.reconcile_refs import run
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import PaperText
from paperz.models.papers import Citation, Paper
from paperz.models.references import ReferenceCheck
from paperz.pipeline.reference_resolution import is_plausible_reference_title
from paperz.pipeline.references import title_similarity, titles_equivalent
from paperz.references.pairing import s2_title_is_short_or_venue_like
from tests.reference_reconciliation_support import (
    TEI_WRAPPER,
    fixtures_of,
    s2_refs,
)

#: The live-case papers of each fixture set: (set_name, paper) params.
LIVE_CASE_PARAMS = [
    pytest.param(
        "eval",
        name,
        id=f"eval:{name}",
        marks=pytest.mark.private_fixtures,
    )
    for name in [
        "cmmlu",
        "ancre",
        "deepnet",
        # fix3 named cases: links that must survive the apply without a wrong merge
        "alpa_citing",
        "interactomics",
        "segclip",
        "modeling_relations",
        "nii_trecvid",
    ]
] + [pytest.param("cases", "live_case", id="cases:live_case")]


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


def _load(set_name: str, name: str) -> dict[str, Any]:
    return fixtures_of(set_name)[name]


async def _seed_live_paper(
    db_session: AsyncSession, set_name: str, name: str
) -> tuple[Paper, InMemoryBlobStore, InMemoryCacheRepo, list[tuple[UUID, UUID]]]:
    """Seed one fixture paper the way the live database had it before R6: the citing paper, its
    stored TEI blob, the S2 response-cache entry with the reference list, and the pre-R6 citation
    edges (linked edges get their cited stub paper re-created from the stored ids/title)."""
    fixture = _load(set_name, name)
    blob_store = InMemoryBlobStore()
    tei = TEI_WRAPPER.format(list_bibl=fixture["tei_list_bibl"])
    key = (await blob_store.put(tei.encode("utf-8"), namespace="tei", ext="xml")).key
    citing = fixture["citing"]
    paper = Paper(
        id=UUID(citing["id"]),
        title=citing["title"],
        year=citing.get("year"),
        arxiv_id=citing.get("arxiv_id"),
        doi=citing.get("doi"),
        status="ready",
    )
    db_session.add(paper)
    await db_session.flush()
    db_session.add(PaperText(paper_id=paper.id, tei_storage_key=key, grobid_version="0.9.1"))

    # the pre-R6 edges: linked ones re-create their cited stub, raw ones are stored as written
    linked_before: list[tuple[UUID, UUID]] = []
    for edge in fixture["edges_before"]:
        ids = ExternalIds(
            doi=edge.get("cited_doi"),
            arxiv_id=edge.get("cited_arxiv"),
            s2_id=edge.get("cited_s2"),
        )
        if edge.get("cited_title") is None and not (ids.doi or ids.arxiv_id or ids.s2_id):
            db_session.add(
                Citation(
                    citing_id=paper.id,
                    cited_id=None,
                    raw_reference=edge.get("raw_reference"),
                    raw_title=edge.get("raw_title"),
                    raw_authors=edge.get("raw_authors"),
                    raw_year=edge.get("raw_year"),
                    raw_url=edge.get("raw_url"),
                    raw_venue=edge.get("raw_venue"),
                    sources=edge.get("sources") or [],
                    contexts=[],
                )
            )
            continue
        stub = None
        for column, value in (
            (Paper.doi, ids.doi),
            (Paper.arxiv_id, ids.arxiv_id),
            (Paper.s2_id, ids.s2_id),
        ):
            if value:
                stub = (
                    await db_session.execute(select(Paper).where(column == value))
                ).scalar_one_or_none()
                if stub is not None:
                    break
        if stub is None:
            stub = Paper(
                title=edge.get("cited_title"),
                year=edge.get("cited_year"),
                doi=ids.doi,
                arxiv_id=ids.arxiv_id,
                s2_id=ids.s2_id,
                status="unprocessed",
                discovered_from=paper.id,
            )
            db_session.add(stub)
            await db_session.flush()
        db_session.add(
            Citation(
                citing_id=paper.id,
                cited_id=stub.id,
                raw_reference=edge.get("raw_reference"),
                raw_title=edge.get("raw_title"),
                sources=edge.get("sources") or [],
                contexts=[],
            )
        )
        linked_before.append((paper.id, stub.id))
    await db_session.flush()

    # the S2 response cache entry with the reference list (the devtool reads it, no network)
    cache = InMemoryCacheRepo()
    refs = s2_refs(fixture)
    payload = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(
            doi=citing.get("doi"), arxiv_id=citing.get("arxiv_id"), s2_id=citing.get("s2_id")
        ),
        title=citing["title"],
        references=refs,
    ).model_dump(mode="json")
    cache_key = fixture.get("s2_cache_key") or f"s2:paper:arxiv:{citing.get('arxiv_id')}"
    await cache.set(
        cache_key,
        CachedResponse(
            status=200,
            body=json.dumps(payload),
            content_type="application/json",
            fetched_at=utcnow(),
        ),
        ttl_s=3600.0,
    )
    return paper, blob_store, cache, linked_before


async def _edges_snapshot(db_session: AsyncSession, paper_id: UUID) -> list[tuple[Any, ...]]:
    rows = (
        (
            await db_session.execute(
                select(Citation).where(Citation.citing_id == paper_id).order_by(Citation.id)
            )
        )
        .scalars()
        .all()
    )
    return [
        (e.id, e.cited_id, e.raw_title, e.raw_reference, e.raw_authors, e.raw_year, e.sources)
        for e in rows
    ]


async def _papers_snapshot(db_session: AsyncSession) -> list[tuple[Any, ...]]:
    rows = (await db_session.execute(select(Paper).order_by(Paper.id))).scalars().all()
    return [(p.id, p.title, p.doi, p.arxiv_id, p.s2_id, p.status) for p in rows]


@pytest.mark.db
@pytest.mark.parametrize("set_name,name", LIVE_CASE_PARAMS)
async def test_devtool_apply_keeps_links_and_attachments(
    db_session: AsyncSession, set_name: str, name: str
) -> None:
    """The devtool's apply on a real live-case paper keeps every pre-existing linked pair (except
    duplicate stubs of the same work / invalid-id junk stubs) and never attaches a GROBID title of
    a different work to a linked edge."""
    paper, blob_store, cache, linked_before = await _seed_live_paper(db_session, set_name, name)
    cited_ids = {cited for _, cited in linked_before}
    cited_papers = (
        {
            p.id: p
            for p in (await db_session.execute(select(Paper).where(Paper.id.in_(cited_ids))))
            .scalars()
            .all()
        }
        if cited_ids
        else {}
    )
    pre_edges = {
        e.id: e
        for e in (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    }

    report = await run(db_session, blob_store, cache, apply=True)
    assert report.papers_scanned == 1

    edges_after = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    linked_after = {e.cited_id for e in edges_after if e.cited_id is not None}
    cited_after = (
        {
            p.id: p
            for p in (
                await db_session.execute(
                    select(Paper).where(
                        Paper.id.in_([e.cited_id for e in edges_after if e.cited_id])
                    )
                )
            )
            .scalars()
            .all()
        }
        if any(e.cited_id for e in edges_after)
        else {}
    )

    lost: list[tuple[UUID, UUID]] = []
    for citing_id, cited in linked_before:
        if cited in linked_after:
            continue
        stub = cited_papers.get(cited)
        if stub is None:
            lost.append((citing_id, cited))
            continue
        # justified removals only: invalid-identifier junk stub, or a duplicate stub of the same
        # work (another pre-existing cited paper that is still linked and is the same work: a
        # shared identifier - a DOI-form arXiv id counts too - or an essentially equal title)
        junk = (stub.doi or "").startswith("<") or (
            stub.arxiv_id is not None and stub.arxiv_id.startswith("<")
        )

        def same_work(a: Paper, b: Paper) -> bool:
            if a.doi and a.doi == b.doi:
                return True
            if a.arxiv_id and a.arxiv_id == b.arxiv_id:
                return True
            if a.s2_id and a.s2_id == b.s2_id:
                return True
            # "10.48550/arxiv.2211.05100" (stored as DOI) vs "2211.05100" (stored as arXiv)
            if a.doi and b.arxiv_id and a.doi.endswith("/arxiv." + b.arxiv_id):
                return True
            if b.doi and a.arxiv_id and b.doi.endswith("/arxiv." + a.arxiv_id):
                return True
            # same work by title: essentially equal, or preprint vs published (TruthfulQA & co.)
            return bool(
                a.title
                and b.title
                and (
                    titles_equivalent(a.title, b.title) or title_similarity(a.title, b.title) >= 0.5
                )
            )

        # a surviving edge of the same work also justifies the removal: shared identifier,
        # equivalent title - or the edge's GROBID raw_title is essentially the removed stub's
        # title (the S2 stub carries venue boilerplate as its title but the edge shows the
        # reference as written, e.g. Alpa)
        duplicate = any(
            other.id in linked_after and same_work(stub, other)
            for other in cited_papers.values()
            if other.id != cited
        ) or any(
            e.cited_id is not None
            and e.raw_title
            and stub.title
            and titles_equivalent(e.raw_title, stub.title)
            for e in edges_after
        )
        if not (junk or duplicate):
            lost.append((citing_id, cited))
    assert not lost, f"{name}: pre-existing linked pairs lost without justification: {lost}"

    # no linked edge carries a newly-set raw_title of a different work (the fix2 mis-attachment
    # bug). Venue/boilerplate titles and title-equivalent variants are benign.
    misattached = []
    for e in edges_after:
        if e.cited_id is None or not e.raw_title:
            continue
        cited_paper = cited_after.get(e.cited_id)
        if cited_paper is None or not cited_paper.title:
            continue
        pre = pre_edges.get(e.id)
        if pre is not None and pre.raw_title == e.raw_title:
            continue  # unchanged from before
        if titles_equivalent(e.raw_title, cited_paper.title):
            continue
        if s2_title_is_short_or_venue_like(e.raw_title) or not is_plausible_reference_title(
            e.raw_title
        ):
            continue  # venue-as-title / damaged title: benign, listed as such
        misattached.append((e.id, e.raw_title, cited_paper.title))
    assert not misattached, (
        f"{name}: GROBID titles of different works on linked edges: {misattached}"
    )


@pytest.mark.db
@pytest.mark.parametrize("set_name,name", LIVE_CASE_PARAMS)
async def test_devtool_second_apply_is_a_noop(
    db_session: AsyncSession, set_name: str, name: str
) -> None:
    """Idempotency on a real live-case paper: the second apply reports zero changes and leaves
    edges, papers and pending checks untouched."""
    paper, blob_store, cache, _ = await _seed_live_paper(db_session, set_name, name)
    await run(db_session, blob_store, cache, apply=True)
    edges1 = await _edges_snapshot(db_session, paper.id)
    papers1 = await _papers_snapshot(db_session)
    checks1 = (
        await db_session.execute(
            select(ReferenceCheck.id, ReferenceCheck.item_key, ReferenceCheck.state)
            .where(ReferenceCheck.citing_id == paper.id)
            .order_by(ReferenceCheck.id)
        )
    ).all()

    report2 = await run(db_session, blob_store, cache, apply=True)
    assert report2.artifacts_dropped == 0
    assert report2.checks_recorded == 0
    assert report2.s2_merged == 0
    assert report2.s2_noise_dropped == 0
    assert report2.invalid_stubs_deleted == 0
    assert report2.enqueued == 0
    assert report2.papers_changed == 0

    assert await _edges_snapshot(db_session, paper.id) == edges1
    assert await _papers_snapshot(db_session) == papers1
    checks2 = (
        await db_session.execute(
            select(ReferenceCheck.id, ReferenceCheck.item_key, ReferenceCheck.state)
            .where(ReferenceCheck.citing_id == paper.id)
            .order_by(ReferenceCheck.id)
        )
    ).all()
    assert checks2 == checks1


def test_parse_step_shares_the_reconciliation_code() -> None:
    """Acceptance E: the parse step runs the same two functions with the same plan as the devtool,
    so the fixes apply to newly parsed papers too (no separate code path to drift)."""
    import paperz.pipeline.steps.parse as parse_step

    src = inspect.getsource(parse_step)
    assert "plan_reconciliation(doc.references, s2_refs)" in src
    assert "apply_grobid_references(" in src
    assert "reconcile_s2_edges(" in src
    assert src.count("plan=plan") >= 2
