"""R3 tests: manual label pools (``auto_label = false``) in the labels service and API — pool
create/update carry the flag (without bumping ``version``), "Label existing papers" refuses a
manual pool with 409, switching auto → manual keeps the existing labelling rows, and the library
pool/label filters work for manual pools too.

The API tests use the same fixtures as ``test_t33_api.py``. Note the test database is migrated to
head, so migration 0015's seeded "My labels" pool is always present — the tests account for it.
"""

from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, PdfStatus
from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.labels import service
from paperz.labels.service import LabelsError
from paperz.models.labels import Label, LabelPool, PaperLabel, PaperPoolLabeling
from paperz.models.papers import Paper
from paperz.schemas.labels import (
    LabelPoolCreate,
    LabelPoolUpdate,
    PaperLabelAddRequest,
)
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db

SEEDED_POOL_NAME = "My labels"


# --------------------------------------------------------------------------- helpers
# ---------------------------------------------------------------------------


async def make_paper(db: AsyncSession, title: str = "A paper", **kwargs: Any) -> Paper:
    kwargs.setdefault("status", PaperStatus.READY)
    kwargs.setdefault("pdf_status", PdfStatus.FOUND)
    paper = Paper(title=title, **kwargs)
    db.add(paper)
    await db.flush()
    return paper


async def make_pool(db: AsyncSession, name: str = "Topics", **kwargs: Any) -> LabelPool:
    pool = LabelPool(name=name, **kwargs)
    db.add(pool)
    await db.flush()
    return pool


async def make_label(db: AsyncSession, pool: LabelPool, name: str, **kwargs: Any) -> Label:
    kwargs.setdefault("created_by", LabelCreatedBy.USER)
    label = Label(pool_id=pool.id, name=name, **kwargs)
    db.add(label)
    await db.flush()
    return label


async def seeded_pool(db: AsyncSession) -> LabelPool:
    """The manual pool migration 0015 seeds into the migrated test database."""
    pool = (
        await db.execute(select(LabelPool).where(LabelPool.name == SEEDED_POOL_NAME))
    ).scalar_one()
    assert pool.auto_label is False
    return pool


# --------------------------------------------------------------------------- service: pools
# ---------------------------------------------------------------------------


async def test_seeded_my_labels_pool_is_manual(db_session: AsyncSession) -> None:
    pool = await seeded_pool(db_session)
    assert pool.description == "Labels you put on papers yourself; never assigned automatically."
    assert pool.archived_at is None
    pools = await service.list_pools(db_session, include_archived=False)
    assert pool.id in {p.id for p in pools}
    out = next(p for p in pools if p.id == pool.id)
    assert out.auto_label is False


async def test_create_pool_with_auto_label_false(db_session: AsyncSession) -> None:
    out = await service.create_pool(
        db_session, LabelPoolCreate(name="Benchmarks", auto_label=False, description="d")
    )
    assert out.auto_label is False
    assert out.version == 1
    # The default stays auto-labelled.
    out2 = await service.create_pool(db_session, LabelPoolCreate(name="Topics"))
    assert out2.auto_label is True


async def test_update_pool_auto_label_does_not_bump_version_and_keeps_rows(
    db_session: AsyncSession,
) -> None:
    pool = await make_pool(db_session, "Topics", auto_label=True)
    paper = await make_paper(db_session)
    db_session.add(
        PaperPoolLabeling(
            paper_id=paper.id,
            pool_id=pool.id,
            model="m",
            prompt_version="label_paper@v1|basis=full_text",
            pool_version=1,
        )
    )
    await db_session.flush()

    # Switching to manual: no version bump, the labelling row stays.
    out = await service.update_pool(db_session, pool.id, LabelPoolUpdate(auto_label=False))
    assert out.auto_label is False
    assert out.version == 1
    row = (
        await db_session.execute(
            select(PaperPoolLabeling).where(
                PaperPoolLabeling.paper_id == paper.id, PaperPoolLabeling.pool_id == pool.id
            )
        )
    ).scalar_one()
    assert row.stale is False  # untouched

    # A description change still bumps the version (even for a manual pool).
    out = await service.update_pool(
        db_session, pool.id, LabelPoolUpdate(description="new description")
    )
    assert out.version == 2 and out.description == "new description"
    assert out.auto_label is False

    # Switching back to auto-labelled: still no version bump.
    out = await service.update_pool(db_session, pool.id, LabelPoolUpdate(auto_label=True))
    assert out.auto_label is True and out.version == 2


# ------------------------------------------------------------------- service: backfill
# -------------------------------------------------------------------


async def test_backfill_refuses_manual_pool_with_409(db_session: AsyncSession) -> None:
    pool = await seeded_pool(db_session)
    await make_paper(db_session)
    for estimate_only in (True, False):
        with pytest.raises(LabelsError) as excinfo:
            await service.label_pool_papers(
                db_session, pool.id, estimate_only=estimate_only, user_id=UUID(int=1)
            )
        assert excinfo.value.status_code == 409
        assert "manual" in excinfo.value.detail
        assert SEEDED_POOL_NAME in excinfo.value.detail


async def test_backfill_still_works_for_auto_pool(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session, "Topics", auto_label=True)
    await make_paper(db_session)
    response = await service.label_pool_papers(
        db_session, pool.id, estimate_only=True, user_id=UUID(int=1)
    )
    assert response.papers == 1  # the seeded manual pool's papers are not this pool's concern
    assert response.enqueued is None


# --------------------------------------------------------------------- service: filters
# ---------------------------------------------------------------------


async def test_pool_and_label_filters_match_manual_pool_labels(db_session: AsyncSession) -> None:
    """Library filters are unchanged: pool → label works for manual pools too."""
    pool = await seeded_pool(db_session)
    paper = await make_paper(db_session)
    other = await make_paper(db_session, title="Other")
    label = await make_label(db_session, pool, "AI Benchmark")
    db_session.add(PaperLabel(paper_id=paper.id, label_id=label.id, source=PaperLabelSource.HUMAN))
    await db_session.flush()

    stmt = select(Paper.id).where(service.papers_pool_filter(pool.id))
    assert (await db_session.execute(stmt)).scalars().all() == [paper.id]
    stmt = select(Paper.id).where(service.papers_label_filter(label.id))
    matched = (await db_session.execute(stmt)).scalars().all()
    assert matched == [paper.id]
    assert other.id not in matched


async def test_human_add_remove_on_manual_pool_works(db_session: AsyncSession) -> None:
    """Human add/remove/create/rename/merge work as for any pool — a manual pool is only special
    for the LLM."""
    pool = await seeded_pool(db_session)
    paper = await make_paper(db_session)
    out = await service.add_paper_label(
        db_session,
        paper.id,
        PaperLabelAddRequest(pool_id=pool.id, name="AI Benchmark"),
        UUID(int=1),
    )
    assert out.pool_id == pool.id and out.source is PaperLabelSource.HUMAN
    label = await service.list_pool_labels(db_session, pool.id, include_merged=False)
    assert [item.name for item in label] == ["AI Benchmark"]

    await service.remove_paper_label(db_session, paper.id, out.label_id)
    # With no LLM row next to it, the human row is deleted outright: nothing remains.
    remaining = (
        (
            await db_session.execute(
                select(PaperLabel).where(
                    PaperLabel.paper_id == paper.id, PaperLabel.label_id == out.label_id
                )
            )
        )
        .scalars()
        .all()
    )
    assert remaining == []


# --------------------------------------------------------------------------- API
# ---------------------------------------------------------------------------


async def test_api_pool_crud_carries_auto_label(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    # The seeded "My labels" is there (migration 0015) and is manual.
    response = await client.get("/api/v1/label-pools")
    assert response.status_code == 200
    seeded = [p for p in response.json()["items"] if p["name"] == SEEDED_POOL_NAME]
    assert len(seeded) == 1 and seeded[0]["auto_label"] is False

    response = await client.post(
        "/api/v1/label-pools",
        json={"name": "Benchmarks", "auto_label": False, "description": "human-curated"},
    )
    assert response.status_code == 200
    pool = response.json()
    assert pool["auto_label"] is False and pool["version"] == 1

    # Flipping the flag does not bump the version.
    response = await client.patch(f"/api/v1/label-pools/{pool['id']}", json={"auto_label": True})
    assert response.status_code == 200
    assert response.json()["auto_label"] is True and response.json()["version"] == 1

    # Default (omitted) is auto-labelled.
    response = await client.post("/api/v1/label-pools", json={"name": "Topics"})
    assert response.status_code == 200
    assert response.json()["auto_label"] is True


async def test_api_backfill_manual_pool_409(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.get("/api/v1/label-pools")
    seeded = next(p for p in response.json()["items"] if p["name"] == SEEDED_POOL_NAME)
    for estimate_only in (True, False):
        response = await client.post(
            f"/api/v1/label-pools/{seeded['id']}/label-papers",
            json={"estimate_only": estimate_only},
        )
        assert response.status_code == 409
        assert "manual" in response.json()["detail"]


async def test_api_papers_pool_filter_works_for_manual_pool(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.get("/api/v1/label-pools")
    seeded_json = next(p for p in response.json()["items"] if p["name"] == SEEDED_POOL_NAME)
    pool = await seeded_pool(db)
    assert str(pool.id) == seeded_json["id"]
    paper = await make_paper(db, title="Benchmarked paper")
    label = await make_label(db, pool, "AI Benchmark")
    db.add(PaperLabel(paper_id=paper.id, label_id=label.id, source=PaperLabelSource.HUMAN))
    await db.flush()

    response = await client.get("/api/v1/papers", params={"pool_id": seeded_json["id"]})
    assert response.status_code == 200
    assert [p["id"] for p in response.json()["items"]] == [str(paper.id)]
    response = await client.get("/api/v1/papers", params={"label_id": str(label.id)})
    assert response.status_code == 200
    assert [p["id"] for p in response.json()["items"]] == [str(paper.id)]
