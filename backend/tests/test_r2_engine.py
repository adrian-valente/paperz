"""R2 tests: the "full rebuild when the label doubled" rule applies only within a manual build —
when the user presses "Update now" the effective mode becomes full, and the estimate shows it
(never automatically: there is no periodic task anymore, see ``test_r2_worker.py``). Also: a
manual build creates the page for a label that has none (the create-page flow).
"""

from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.fakes import FakeLlmClient
from paperz.contracts.labels import ReviewBuildMode, ReviewBuildState, ReviewTrigger
from paperz.models.labels import Label
from paperz.models.reviews import ReviewPage
from paperz.reviews.engine import ReviewEngine, estimate_rebuild
from paperz.reviews.store import page_out
from tests.test_t34_support import (
    FROZEN_NOW,
    add_paper_label,
    make_label,
    make_page,
    make_paper,
    make_pool,
    make_run,
    make_summary,
    review_prompts,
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


async def _label_with_papers(db_session: AsyncSession, n: int) -> Label:
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, "diffusion")
    for i in range(1, n + 1):
        paper = await make_paper(db_session, f"d{i}", title=f"Paper {i}")
        await make_summary(db_session, paper)
        await add_paper_label(db_session, paper, label, at=FROZEN_NOW)
    return label


async def test_update_now_estimate_shows_full_when_the_label_doubled(
    db_session: AsyncSession,
) -> None:
    """The label's paper count doubled since its last full build: pressing "Update now"
    (incremental requested) is estimated as a full rebuild — the estimate shows the effective
    mode."""
    label = await _label_with_papers(db_session, 4)
    await make_page(
        db_session,
        label,
        content_md="# Old page",
        updated_at=FROZEN_NOW - timedelta(days=5),
        built_through=FROZEN_NOW - timedelta(days=5),
        last_full_build_at=FROZEN_NOW - timedelta(days=5),
        papers_at_full_build=2,
    )
    estimate = await estimate_rebuild(
        db_session,
        review_prompts(),
        label.id,
        ReviewBuildMode.INCREMENTAL,  # "Update now"
        models={},
        prices={},
    )
    assert estimate is not None
    assert estimate.mode == ReviewBuildMode.FULL  # the effective mode, shown in the estimate
    assert estimate.papers == 4
    assert estimate.estimated_calls == 2  # one cluster + composition


async def test_update_now_runs_full_when_the_label_doubled(
    db_session: AsyncSession,
    engine: ReviewEngine,
    llm: FakeLlmClient,
) -> None:
    label = await _label_with_papers(db_session, 4)
    await make_page(
        db_session,
        label,
        content_md="# Old page",
        updated_at=FROZEN_NOW - timedelta(days=5),
        built_through=FROZEN_NOW - timedelta(days=5),
        last_full_build_at=FROZEN_NOW - timedelta(days=5),
        papers_at_full_build=2,
    )
    run = await make_run(db_session, ReviewTrigger.MANUAL)
    result = await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.MANUAL, requested_mode=ReviewBuildMode.INCREMENTAL
    )
    assert result.mode == ReviewBuildMode.FULL  # the effective mode of "Update now"
    assert result.state == ReviewBuildState.DONE
    page = await db_session.get(ReviewPage, label.id)
    assert page is not None
    assert page.last_full_build_at == FROZEN_NOW
    assert page.papers_at_full_build == 4


async def test_manual_build_creates_the_page_for_a_label_without_one(
    db_session: AsyncSession,
    engine: ReviewEngine,
) -> None:
    """The create-page flow at engine level: a label with no page gets one from the manual build,
    and ``page_out`` then reports ``has_page = true``."""
    label = await _label_with_papers(db_session, 2)
    out = await page_out(db_session, label, await db_session.get(ReviewPage, label.id))
    assert out.has_page is False
    run = await make_run(db_session, ReviewTrigger.MANUAL)
    result = await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.MANUAL, requested_mode=ReviewBuildMode.FULL
    )
    assert result.state == ReviewBuildState.DONE
    page = await db_session.get(ReviewPage, label.id)
    assert page is not None and page.content_md != ""
    out = await page_out(db_session, label, page)
    assert out.has_page is True
    assert out.last_built_at == FROZEN_NOW
