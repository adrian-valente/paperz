"""T48: the review LLM's ``change_summary`` is stored on the revision and exposed by the API
(design §6.8; sprint 4 T48, migration 0017).

``review_page_revisions.change_summary`` carries the ``review_update`` / ``review_rebuild``
output's own summary of what the build changed, for LLM saves only — human saves, restores and
merges leave it NULL. The revision schemas expose it (``ReviewRevisionSummary`` /
``ReviewRevisionOut``), so the revision history can show it.
"""

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.labels import ReviewAuthor, ReviewBuildMode, ReviewBuildState, ReviewTrigger
from paperz.models.labels import Label
from paperz.models.reviews import ReviewPageRevision
from paperz.models.users import User
from paperz.reviews import service as review_service
from paperz.reviews.engine import ReviewEngine
from paperz.reviews.store import revision_out, revision_summary, write_save
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_t34_support import (
    FROZEN_NOW,
    add_paper_label,
    make_label,
    make_paper,
    make_pool,
    make_run,
    make_summary,
    make_user,
)
from tests.test_t34_support import (
    clock as clock,  # fixture re-export
)
from tests.test_t34_support import (
    db_sm as db_sm,  # fixture re-export
)
from tests.test_t34_support import (
    engine as engine,  # fixture re-export
)
from tests.test_t34_support import (
    llm as llm,  # fixture re-export
)
from tests.test_t34_support import (
    publisher as publisher,  # fixture re-export
)

pytestmark = pytest.mark.db


async def _label_with_paper(db_session: AsyncSession) -> Label:
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, "diffusion")
    paper = await make_paper(db_session, "d1", title="Paper 1")
    await make_summary(db_session, paper)
    await add_paper_label(db_session, paper, label, at=FROZEN_NOW)
    return label


async def test_t48_llm_build_stores_change_summary_on_the_revision(
    db_session: AsyncSession, engine: ReviewEngine
) -> None:
    """The fake LLM answers ``review_update`` with change_summary "integrated the new papers":
    after a manual incremental build, the written revision carries it."""
    label = await _label_with_paper(db_session)
    run = await make_run(db_session, ReviewTrigger.MANUAL)
    result = await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.MANUAL, requested_mode=ReviewBuildMode.INCREMENTAL
    )
    assert result.state == ReviewBuildState.DONE
    assert result.revision_id is not None
    revision = await db_session.get(ReviewPageRevision, result.revision_id)
    assert revision is not None
    assert revision.author == ReviewAuthor.LLM
    assert revision.change_summary == "integrated the new papers"
    # … and the projections expose it.
    assert revision_summary(revision).change_summary == "integrated the new papers"
    assert revision_out(revision).change_summary == "integrated the new papers"


async def test_t48_human_save_restore_and_merge_leave_change_summary_null(
    db_session: AsyncSession,
) -> None:
    user_id = await make_user(db_session)
    label = await _label_with_paper(db_session)
    # Human edit.
    saved = await review_service.save_page(
        db_session,
        label_id=label.id,
        content_md="# Edited by hand",
        base_updated_at=None,
        user_id=user_id,
        now=FROZEN_NOW,
    )
    assert saved is not None
    assert saved.revision.change_summary is None
    # Restore of an older revision.
    restored = await review_service.restore_revision(
        db_session,
        label_id=label.id,
        revision_id=saved.revision.id,
        user_id=user_id,
        now=FROZEN_NOW,
    )
    assert restored is not None
    assert restored.revision.change_summary is None
    # write_save directly: an LLM author keeps the summary, a user author drops it.
    _page, llm_rev = await write_save(
        db_session,
        label_id=label.id,
        content_md="# LLM",
        author=ReviewAuthor.LLM,
        user_id=None,
        trigger=ReviewTrigger.MANUAL,
        model="mistral-large-4",
        now=FROZEN_NOW,
        change_summary="llm summary",
    )
    assert llm_rev.change_summary == "llm summary"
    _page, user_rev = await write_save(
        db_session,
        label_id=label.id,
        content_md="# User",
        author=ReviewAuthor.USER,
        user_id=user_id,
        trigger=ReviewTrigger.EDIT,
        model=None,
        now=FROZEN_NOW,
        change_summary="should be dropped",
    )
    assert user_rev.change_summary is None


async def test_t48_revisions_api_exposes_change_summary(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """Through the API: a human edit's revision has ``change_summary = null`` in the list, and an
    LLM-written revision carries its summary (written here directly through ``write_save``, the
    same primitive the engine's apply phase uses)."""
    pool = await make_pool(db)
    label = await make_label(db, pool, "diffusion")
    paper = await make_paper(db, "api-p1", title="Paper 1")
    await make_summary(db, paper)
    await add_paper_label(db, paper, label, at=FROZEN_NOW)
    user = (await db.execute(select(User))).scalars().first()
    assert user is not None

    response = await client.put(
        f"/api/v1/labels/{label.id}/review",
        json={"content_md": "# Human edit", "base_updated_at": None},
    )
    assert response.status_code == 200, response.text
    assert response.json()["revision"]["change_summary"] is None

    # An LLM save (as the engine's apply_build writes it).
    await write_save(
        db,
        label_id=label.id,
        content_md="# Built by the LLM",
        author=ReviewAuthor.LLM,
        user_id=None,
        trigger=ReviewTrigger.MANUAL,
        model="mistral-large-4",
        now=FROZEN_NOW,
        change_summary="integrated the new papers",
    )
    await db.flush()

    response = await client.get(f"/api/v1/labels/{label.id}/review/revisions")
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    by_author = {item["author"]: item for item in items}
    assert by_author["user"]["change_summary"] is None
    assert by_author["llm"]["change_summary"] == "integrated the new papers"
    # The single-revision endpoint carries it too.
    response = await client.get(
        f"/api/v1/labels/{label.id}/review/revisions/{by_author['llm']['id']}"
    )
    assert response.status_code == 200
    assert response.json()["change_summary"] == "integrated the new papers"
