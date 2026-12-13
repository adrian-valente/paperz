"""Deleting a library paper (follow-up round D2): ``GET /papers/{id}/deletion-impact`` and
``DELETE /papers/{id}``.

Covers the impact counts (including the by-others splits and the untitled/landing-URL case, plus
a query-count bound), the 404 and both 409s (``not_in_library``, running item), the delete's
cascade and SET NULL tables, the citers' raw fields (filled only where NULL, ``raw_url`` from
DOI else arXiv else landing URL), the orphan references (deleted while shared ones and those
with human data or a pending check stay), the queued/parked/failed items going with the paper,
the ``PaperDeleted`` event, the blob keys becoming GC orphans, and a review page citing the
deleted paper still rendering.
"""

import uuid
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.annotations import AnnotationColor
from paperz.contracts.domain import (
    ArtifactKind,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SourceName,
    UserRole,
)
from paperz.contracts.events import PaperDeleted
from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.core.blob_gc import referenced_blob_keys
from paperz.models.analysis import PaperSection, PaperText, PaperType, Summary
from paperz.models.annotations import Annotation
from paperz.models.labels import Label, LabelPool, PaperLabel
from paperz.models.llm import LlmUsage
from paperz.models.papers import Artifact, Author, Citation, Paper, PaperAuthor
from paperz.models.queue import QueueItem, StepTiming
from paperz.models.references import ReferenceCheck
from paperz.models.reviews import ReviewPage, ReviewPageRevision
from paperz.models.users import User, UserPaperState
from paperz.schemas.papers import PaperDeletionImpact
from tests.test_api_support import TEST_USER
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_library_counts import select_counter as select_counter  # fixture re-export

pytestmark = pytest.mark.db

UNKNOWN = UUID("00000000-0000-4000-8000-000000000000")

OTHER_USER = UUID("22222222-2222-4222-8222-222222222222")


_ADDED = object()


async def _paper(
    db: AsyncSession,
    title: str | None = "A library paper",
    *,
    in_library: bool = True,
    status: PaperStatus = PaperStatus.READY,
    added_by: UUID | object | None = _ADDED,
    **kwargs: object,
) -> Paper:
    paper = Paper(
        title=title,
        status=status,
        pdf_status=PdfStatus.FOUND,
        in_library=in_library,
        added_by=TEST_USER.id if added_by is _ADDED else added_by,
        **kwargs,
    )
    db.add(paper)
    await db.flush()
    return paper


async def _other_user(db: AsyncSession) -> User:
    user = User(
        id=OTHER_USER,
        email="grace@example.org",
        password_hash="not-a-real-hash",
        name="Grace Hopper",
        role=UserRole.MEMBER,
    )
    db.add(user)
    await db.flush()
    return user


async def _cite(
    db: AsyncSession,
    citing: Paper,
    cited: Paper | None,
    *,
    raw: str | None = None,
    raw_title: str | None = None,
    raw_year: int | None = None,
    raw_authors: str | None = None,
    raw_venue: str | None = None,
    raw_url: str | None = None,
) -> Citation:
    edge = Citation(
        citing_id=citing.id,
        cited_id=cited.id if cited is not None else None,
        raw_reference=raw,
        raw_title=raw_title,
        raw_year=raw_year,
        raw_authors=raw_authors,
        raw_venue=raw_venue,
        raw_url=raw_url,
    )
    db.add(edge)
    await db.flush()
    return edge


async def _queue_item(db: AsyncSession, paper: Paper, state: QueueItemState) -> QueueItem:
    item = QueueItem(
        paper_id=paper.id,
        kind=QueueItemKind.PROCESS,
        state=state,
        priority=40,
        enqueued_by=TEST_USER.id,
    )
    db.add(item)
    await db.flush()
    return item


async def _pool_label(db: AsyncSession, name: str) -> tuple[LabelPool, Label]:
    pool = LabelPool(name=f"Pool {name}", description="pool")
    db.add(pool)
    await db.flush()
    label = Label(
        pool_id=pool.id,
        name=name,
        description=name,
        created_by=LabelCreatedBy.LLM,
    )
    db.add(label)
    await db.flush()
    return pool, label


async def _assign(
    db: AsyncSession,
    paper: Paper,
    label: Label,
    *,
    source: PaperLabelSource = PaperLabelSource.LLM,
    rejected: bool = False,
) -> None:
    db.add(
        PaperLabel(
            paper_id=paper.id,
            label_id=label.id,
            source=source,
            rejected=rejected,
            confidence=0.9 if source is PaperLabelSource.LLM else None,
        )
    )
    await db.flush()


async def _pdf_artifact(db: AsyncSession, paper: Paper, storage_key: str | None = None) -> Artifact:
    artifact = Artifact(
        paper_id=paper.id,
        kind=ArtifactKind.PDF,
        storage_key=storage_key or f"pdf/{uuid.uuid4().hex}.pdf",
        mime="application/pdf",
        source=SourceName.UPLOAD,
    )
    db.add(artifact)
    await db.flush()
    return artifact


async def _annotation(
    db: AsyncSession, paper: Paper, artifact: Artifact, user_id: UUID
) -> Annotation:
    row = Annotation(
        paper_id=paper.id,
        artifact_id=artifact.id,
        user_id=user_id,
        page=1,
        rects=[{"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.25}],
        quote="A quoted line",
        color=AnnotationColor.YELLOW,
    )
    db.add(row)
    await db.flush()
    return row


async def _note(db: AsyncSession, paper: Paper, user_id: UUID, text: str) -> None:
    db.add(UserPaperState(user_id=user_id, paper_id=paper.id, note_md=text))
    await db.flush()


async def _exists(db: AsyncSession, model: type, **conds: object) -> bool:
    stmt = select(func.count()).select_from(model)
    for key, value in conds.items():
        stmt = stmt.where(getattr(model, key) == value)
    return int((await db.execute(stmt)).scalar_one()) > 0


# --------------------------------------------------------------------------- impact: auth, 404, 409
# ---------------------------------------------------------------------------


async def test_impact_requires_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get(f"/api/v1/papers/{UNKNOWN}/deletion-impact")).status_code == 401
    assert (await client.delete(f"/api/v1/papers/{UNKNOWN}")).status_code == 401


async def test_impact_and_delete_unknown_paper_404(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.get(f"/api/v1/papers/{UNKNOWN}/deletion-impact")
    assert response.status_code == 404
    assert response.json()["detail"] == "paper not found"
    response = await client.delete(f"/api/v1/papers/{UNKNOWN}")
    assert response.status_code == 404
    assert response.json()["detail"] == "paper not found"


async def test_impact_and_delete_reference_409_not_in_library(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    reference = await _paper(
        db, "a reference", in_library=False, added_by=None, status=PaperStatus.UNPROCESSED
    )
    response = await client.get(f"/api/v1/papers/{reference.id}/deletion-impact")
    assert response.status_code == 409
    assert response.json()["detail"] == "not_in_library"
    response = await client.delete(f"/api/v1/papers/{reference.id}")
    assert response.status_code == 409
    assert response.json()["detail"] == "not_in_library"
    assert await db.get(Paper, reference.id) is not None


# --------------------------------------------------------------------------- impact: counts
# ---------------------------------------------------------------------------


async def test_deletion_impact_counts(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await _other_user(db)
    paper = await _paper(
        db,
        "Impactful paper",
        year=2024,
        venue="ExampleConf",
        doi="10.1234/impact",
    )
    db.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.LANDING_URL,
            url="https://example.org/landing",
            source=SourceName.HUMAN,
        )
    )
    pdf = await _pdf_artifact(db, paper)
    await _annotation(db, paper, pdf, TEST_USER.id)  # the caller's own
    await _annotation(db, paper, pdf, OTHER_USER)  # by another user
    await _annotation(db, paper, pdf, OTHER_USER)
    await _note(db, paper, TEST_USER.id, "my note")
    await _note(db, paper, OTHER_USER, "their note")
    _, label_a = await _pool_label(db, "alpha")
    _, label_b = await _pool_label(db, "beta")
    _, label_c = await _pool_label(db, "gamma")
    await _assign(db, paper, label_a)
    await _assign(db, paper, label_b, source=PaperLabelSource.HUMAN)
    await _assign(db, paper, label_c, rejected=True)  # rejected: not effective
    await _assign(db, paper, label_c, source=PaperLabelSource.HUMAN, rejected=True)
    citer_one = await _paper(db, "citer one")
    citer_two = await _paper(db, "citer two")
    reference_citer = await _paper(db, "reference citer", in_library=False, added_by=None)
    await _cite(db, citer_one, paper)
    await _cite(db, citer_two, paper)
    await _cite(db, reference_citer, paper)  # a reference citer is not a library citer

    response = await client.get(f"/api/v1/papers/{paper.id}/deletion-impact")
    assert response.status_code == 200
    impact = PaperDeletionImpact.model_validate(response.json())
    assert impact.title == "Impactful paper"
    assert impact.landing_url == "https://example.org/landing"
    assert impact.annotations == 3
    assert impact.annotations_by_others == 2
    assert impact.has_own_note is True
    assert impact.other_notes == [OTHER_USER]
    assert {label.name for label in impact.labels} == {"alpha", "beta"}
    assert set(impact.citing_library_papers) == {citer_one.id, citer_two.id}
    assert impact.processing is False


async def test_deletion_impact_untitled_paper_shows_landing_url(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, None, status=PaperStatus.FAILED)
    db.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.LANDING_URL,
            url="https://www.alphaxiv.org/abs/2611.mistral-large-4",
            source=SourceName.HUMAN,
        )
    )
    await db.flush()
    response = await client.get(f"/api/v1/papers/{paper.id}/deletion-impact")
    assert response.status_code == 200
    impact = PaperDeletionImpact.model_validate(response.json())
    assert impact.title is None
    assert impact.landing_url == "https://www.alphaxiv.org/abs/2611.mistral-large-4"
    assert impact.annotations == 0
    assert impact.annotations_by_others == 0
    assert impact.has_own_note is False
    assert impact.other_notes == []
    assert impact.labels == []
    assert impact.citing_library_papers == []
    assert impact.processing is False


async def test_deletion_impact_processing_when_running(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, "running paper", status=PaperStatus.ANALYZING)
    await _queue_item(db, paper, QueueItemState.RUNNING)
    response = await client.get(f"/api/v1/papers/{paper.id}/deletion-impact")
    assert response.status_code == 200
    assert PaperDeletionImpact.model_validate(response.json()).processing is True


async def test_deletion_impact_query_count(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, select_counter: dict[str, int]
) -> None:
    """One query per count: the endpoint stays a handful of SELECTs no matter how much is
    attached to the paper."""
    await _other_user(db)
    paper = await _paper(db, "counted paper")
    pdf = await _pdf_artifact(db, paper)
    for i in range(5):
        await _annotation(db, paper, pdf, OTHER_USER if i % 2 else TEST_USER.id)
    await _note(db, paper, TEST_USER.id, "note")
    await _note(db, paper, OTHER_USER, "note")
    _, label = await _pool_label(db, "alpha")
    await _assign(db, paper, label)
    citer = await _paper(db, "citer")
    await _cite(db, citer, paper)
    await _queue_item(db, paper, QueueItemState.QUEUED)

    select_counter["selects"] = 0
    response = await client.get(f"/api/v1/papers/{paper.id}/deletion-impact")
    assert response.status_code == 200
    assert select_counter["selects"] <= 8


# ---------------------------------------------------- delete: 409 running, queue items
# ---------------------------------------------------------------------------


async def test_delete_while_running_409(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, "running paper", status=PaperStatus.ANALYZING)
    await _queue_item(db, paper, QueueItemState.RUNNING)
    response = await client.delete(f"/api/v1/papers/{paper.id}")
    assert response.status_code == 409
    assert "being processed" in response.json()["detail"]
    assert await db.get(Paper, paper.id) is not None
    assert await _exists(db, QueueItem, paper_id=paper.id)


async def test_delete_removes_queued_parked_and_failed_items(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    for state in (QueueItemState.QUEUED, QueueItemState.PARKED, QueueItemState.FAILED):
        paper = await _paper(db, f"paper {state.value}", status=PaperStatus.QUEUED)
        await _queue_item(db, paper, state)
        response = await client.delete(f"/api/v1/papers/{paper.id}")
        assert response.status_code == 204
        assert response.content == b""
        assert not await _exists(db, Paper, id=paper.id)
        assert not await _exists(db, QueueItem, paper_id=paper.id)


# ---------------------------------------------------- delete: cascade and SET NULL
# ---------------------------------------------------------------------------


async def test_delete_cascades_artifacts_and_sets_null(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, "doomed paper")
    pdf = await _pdf_artifact(db, paper, storage_key="pdf/aa/bb/" + "a" * 64 + ".pdf")
    db.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.LANDING_URL,
            url="https://example.org/landing",
            source=SourceName.HUMAN,
        )
    )
    db.add(PaperText(paper_id=paper.id, tei_storage_key="tei/cc/dd/" + "b" * 64 + ".xml"))
    db.add(PaperSection(paper_id=paper.id, ordinal=1, kind="intro", text="Intro text"))
    paper_type = (
        await db.execute(select(PaperType).where(PaperType.active.is_(True)).limit(1))
    ).scalar_one()
    db.add(
        Summary(
            paper_id=paper.id,
            version=1,
            primary_type_id=paper_type.id,
            content={"tldr": "x"},
            tldr="A tldr",
        )
    )
    author = Author(name="Ada Lovelace")
    db.add(author)
    await db.flush()
    db.add(PaperAuthor(paper_id=paper.id, author_id=author.id, position=0))
    await _annotation(db, paper, pdf, TEST_USER.id)
    await _note(db, paper, TEST_USER.id, "note")
    _, label = await _pool_label(db, "alpha")
    db.add(
        Label(
            pool_id=label.pool_id,
            name="from-paper",
            description="d",
            created_by=LabelCreatedBy.LLM,
            created_from_paper_id=paper.id,
        )
    )
    await db.flush()
    await _assign(db, paper, label)
    await _queue_item(db, paper, QueueItemState.DONE)
    db.add(StepTiming(queue_item_id=None, paper_id=paper.id, step="resolve", duration_ms=12))
    db.add(
        LlmUsage(task="summarize", model="m", input_tokens=1, output_tokens=1, paper_id=paper.id)
    )
    other = await _paper(db, "other paper", discovered_from=paper.id)
    await db.flush()

    response = await client.delete(f"/api/v1/papers/{paper.id}")
    assert response.status_code == 204

    assert not await _exists(db, Paper, id=paper.id)
    assert not await _exists(db, Artifact, paper_id=paper.id)
    assert not await _exists(db, PaperText, paper_id=paper.id)
    assert not await _exists(db, PaperSection, paper_id=paper.id)
    assert not await _exists(db, Summary, paper_id=paper.id)
    assert not await _exists(db, PaperAuthor, paper_id=paper.id)
    assert not await _exists(db, Annotation, paper_id=paper.id)
    assert not await _exists(db, UserPaperState, paper_id=paper.id)
    assert not await _exists(db, PaperLabel, paper_id=paper.id)
    assert not await _exists(db, QueueItem, paper_id=paper.id)
    # SET NULL tables keep their rows with the paper link cleared.
    usage = (await db.execute(select(LlmUsage))).scalars().all()
    assert len(usage) == 1 and usage[0].paper_id is None
    timing = (await db.execute(select(StepTiming))).scalars().all()
    assert len(timing) == 1 and timing[0].paper_id is None
    kept_label = (await db.execute(select(Label).where(Label.name == "from-paper"))).scalar_one()
    assert kept_label.created_from_paper_id is None
    refreshed = (
        await db.execute(
            select(Paper).where(Paper.id == other.id).execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert refreshed.discovered_from is None


async def test_delete_leaves_blob_keys_as_gc_orphans(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """The delete does not touch the blob store: the paper's artifact / paper_text rows are
    gone, so the daily blob GC's ``referenced_blob_keys`` no longer lists the keys and collects
    them once past the minimum age."""
    paper = await _paper(db, "blobbed paper")
    pdf_key = "pdf/aa/bb/" + "a" * 64 + ".pdf"
    tei_key = "tei/cc/dd/" + "b" * 64 + ".xml"
    await _pdf_artifact(db, paper, storage_key=pdf_key)
    db.add(PaperText(paper_id=paper.id, tei_storage_key=tei_key))
    await db.flush()
    assert pdf_key in await referenced_blob_keys(db)
    assert tei_key in await referenced_blob_keys(db)

    response = await client.delete(f"/api/v1/papers/{paper.id}")
    assert response.status_code == 204
    keys = await referenced_blob_keys(db)
    assert pdf_key not in keys
    assert tei_key not in keys


# -------------------------------------- delete: citers keep the reference as written
# ---------------------------------------------------------------------------


async def test_delete_fills_citers_raw_fields_only_where_null(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    doi_paper = await _paper(
        db, "Cited with DOI", year=2020, venue="Venue A", doi="10.1234/doi", arxiv_id="2001.00001"
    )
    for position, name in enumerate(["Ada Lovelace", "Grace Hopper", "Alan Turing"]):
        author = Author(name=name)
        db.add(author)
        await db.flush()
        db.add(PaperAuthor(paper_id=doi_paper.id, author_id=author.id, position=position))

    arxiv_paper = await _paper(db, "Cited arXiv only", arxiv_id="2002.00002", year=2021)
    arxiv_author = Author(name="Alan Turing")
    db.add(arxiv_author)
    await db.flush()
    db.add(PaperAuthor(paper_id=arxiv_paper.id, author_id=arxiv_author.id, position=0))
    landing_paper = await _paper(db, "Cited landing only", status=PaperStatus.FAILED)
    db.add(
        Artifact(
            paper_id=landing_paper.id,
            kind=ArtifactKind.LANDING_URL,
            url="https://www.alphaxiv.org/abs/2611.mistral-large-4",
            source=SourceName.HUMAN,
        )
    )

    citer = await _paper(db, "the citer")
    edge_doi = await _cite(db, citer, doi_paper)  # all raw fields NULL
    edge_partial = await _cite(
        db,
        citer,
        arxiv_paper,
        raw_title="Kept title",
        raw_year=1999,
        raw_url="https://kept.example/x",
    )
    edge_landing = await _cite(db, citer, landing_paper, raw="Some raw ref.")

    for paper in (doi_paper, arxiv_paper, landing_paper):
        response = await client.delete(f"/api/v1/papers/{paper.id}")
        assert response.status_code == 204

    edges = {
        edge.id: edge
        for edge in (await db.execute(select(Citation).execution_options(populate_existing=True)))
        .scalars()
        .all()
    }
    doi_edge = edges[edge_doi.id]
    assert doi_edge.cited_id is None
    assert doi_edge.raw_title == "Cited with DOI"
    assert doi_edge.raw_year == 2020
    assert doi_edge.raw_authors == "A. Lovelace, G. Hopper et al."
    assert doi_edge.raw_venue == "Venue A"
    assert doi_edge.raw_url == "https://doi.org/10.1234/doi"  # DOI wins over arXiv
    partial = edges[edge_partial.id]
    assert partial.cited_id is None
    assert partial.raw_title == "Kept title"  # not overwritten
    assert partial.raw_year == 1999
    assert partial.raw_url == "https://kept.example/x"
    assert partial.raw_authors == "A. Turing"  # filled where NULL, from the arXiv paper's author
    assert partial.raw_venue is None  # the arXiv paper has no venue: stays NULL
    landing = edges[edge_landing.id]
    assert landing.cited_id is None
    assert landing.raw_title == "Cited landing only"
    assert (
        landing.raw_url == "https://www.alphaxiv.org/abs/2611.mistral-large-4"
    )  # no DOI/arXiv: landing URL


# ---------------------------------------------------- delete: orphan references
# ---------------------------------------------------------------------------


async def test_delete_removes_orphan_references_only(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await _other_user(db)
    paper = await _paper(db, "the deleted citer")
    orphan = await _paper(
        db, "orphan", in_library=False, added_by=None, status=PaperStatus.UNPROCESSED
    )
    shared = await _paper(
        db, "shared", in_library=False, added_by=None, status=PaperStatus.UNPROCESSED
    )
    with_note = await _paper(
        db, "with note", in_library=False, added_by=None, status=PaperStatus.UNPROCESSED
    )
    with_check = await _paper(
        db,
        "with pending check",
        in_library=False,
        added_by=None,
        status=PaperStatus.UNPROCESSED,
        doi="10.1234/checked",
    )
    in_library_ref = await _paper(db, "library ref", in_library=True)
    await _cite(db, paper, orphan)
    await _cite(db, paper, shared)
    await _cite(db, paper, with_note)
    await _cite(db, paper, with_check)
    await _cite(db, paper, in_library_ref)
    other_citer = await _paper(db, "other citer")
    await _cite(db, other_citer, shared)  # shared is still cited by another paper
    await _note(db, with_note, OTHER_USER, "a note on the reference")
    db.add(
        ReferenceCheck(
            citing_id=other_citer.id,
            kind="link_check",
            state="pending",
            item_key="s2:checked",
            reference_json={"raw": "x"},
            candidate_json={"ids": {"doi": "10.1234/checked"}},
        )
    )
    await db.flush()

    response = await client.delete(f"/api/v1/papers/{paper.id}")
    assert response.status_code == 204

    assert not await _exists(db, Paper, id=orphan.id)  # the orphan went
    assert await db.get(Paper, shared.id) is not None  # still cited
    assert await db.get(Paper, with_note.id) is not None  # human data
    assert await db.get(Paper, with_check.id) is not None  # pending check points at it
    assert await db.get(Paper, in_library_ref.id) is not None  # in the library
    # The deleted paper's own edges are gone (citing_id CASCADE).
    assert not await _exists(db, Citation, citing_id=paper.id)


# -------------------------------------- delete: event + review page
# ---------------------------------------------------------------------------


async def test_delete_publishes_paper_deleted(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    import paperz.api.papers as papers_api

    published: list[object] = []

    async def fake_publish(session: AsyncSession, event: object) -> None:
        published.append(event)

    monkeypatch.setattr(papers_api, "publish", fake_publish)
    paper = await _paper(db, "evented paper")
    response = await client.delete(f"/api/v1/papers/{paper.id}")
    assert response.status_code == 204
    assert published == [PaperDeleted(paper_id=paper.id)]


async def test_review_page_citing_deleted_paper_still_renders(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, "Cited in a review", citation_key="cited2024paper")
    pool = LabelPool(name="Topics", description="pool")
    db.add(pool)
    await db.flush()
    label = Label(pool_id=pool.id, name="diffusion", description="d", created_by=LabelCreatedBy.LLM)
    db.add(label)
    await db.flush()
    db.add(ReviewPage(label_id=label.id, content_md="As shown before [@cited2024paper], ..."))
    db.add(
        ReviewPageRevision(
            label_id=label.id,
            content_md="As shown before [@cited2024paper], ...",
            author="user",
            user_id=TEST_USER.id,
            trigger="edit",
        )
    )
    await db.flush()

    response = await client.delete(f"/api/v1/papers/{paper.id}")
    assert response.status_code == 204

    # The review page read still answers 200 with the citation as plain Markdown; the paper
    # detail is gone (404).
    page_response = await client.get(f"/api/v1/labels/{label.id}/review")
    assert page_response.status_code == 200
    assert page_response.json()["content_md"] == "As shown before [@cited2024paper], ..."
    assert (await client.get(f"/api/v1/papers/{paper.id}")).status_code == 404
