"""The human-edit race guard under a frozen clock, when the page already exists at plan time.

Under a frozen clock every save shares ``created_at`` and ``updated_at``, and revision ids are
random UUIDs, so neither can tell which revision is the newest. An LLM result must still never
overwrite a human save made after the build started (design §3): the page fingerprint counts the
revisions (:func:`paperz.reviews.store.page_fingerprint`).

The race test in ``test_reviews_engine.py`` covers a page that did not exist at plan time (a single
revision, so no tie). This test covers the existing-page case and loops, because an
order-dependent tiebreak on random ids would only fail some of the iterations.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.fakes import FakeLlmClient, RecordingPublisher
from paperz.contracts.labels import ReviewBuildMode, ReviewBuildState, ReviewTrigger
from paperz.models.reviews import ReviewPage
from paperz.reviews import service
from paperz.reviews.engine import ReviewEngine
from tests.test_reviews_support import (
    FROZEN_NOW,
    Clock,
    add_paper_label,
    make_label,
    make_paper,
    make_pool,
    make_run,
    make_summary,
    make_user,
)
from tests.test_reviews_support import (
    clock as clock,  # fixture re-export,
)
from tests.test_reviews_support import (
    db_sm as db_sm,  # fixture re-export,
)
from tests.test_reviews_support import (
    engine as engine,  # fixture re-export,
)
from tests.test_reviews_support import (
    llm as llm,  # fixture re-export,
)
from tests.test_reviews_support import (
    publisher as publisher,  # fixture re-export,
)

pytestmark = pytest.mark.db

ITERATIONS = 16


def _expire_pages(db_session: AsyncSession) -> None:
    """The engine writes through its own sessions (savepoints on the same connection); expire the
    review rows in the test session's identity map so reads see the engine's changes."""
    from paperz.models.reviews import ReviewBuildRun, ReviewPage, ReviewPageRevision

    for obj in list(db_session.identity_map.values()):
        if isinstance(obj, (ReviewBuildRun, ReviewPage, ReviewPageRevision)):
            db_session.expire(obj)


async def test_human_save_during_build_with_existing_page_is_always_discarded(
    db_session: AsyncSession,
    engine: ReviewEngine,
    llm: FakeLlmClient,
    clock: Clock,
    publisher: RecordingPublisher,
) -> None:
    user_id = await make_user(db_session)
    overwritten = 0
    for i in range(ITERATIONS):
        pool = await make_pool(db_session, f"Pool{i}")
        label = await make_label(db_session, pool, f"label{i}")
        paper = await make_paper(db_session, f"race{i}", title=f"Race paper {i}")
        await make_summary(db_session, paper)
        await add_paper_label(db_session, paper, label, at=FROZEN_NOW)

        # the page exists and already has one revision (all timestamps frozen at FROZEN_NOW)
        await service.save_page(
            db_session,
            label_id=label.id,
            content_md=f"# Human v1 ({i})",
            base_updated_at=None,
            user_id=user_id,
            now=clock.now,
        )
        run = await make_run(db_session, ReviewTrigger.MANUAL)
        plan = await engine.plan_build(
            label.id, trigger=ReviewTrigger.MANUAL, requested_mode=ReviewBuildMode.INCREMENTAL
        )
        assert plan is not None
        outputs = await engine.run_llm(plan)
        assert outputs is not None

        # a human saves the page while the build is running — same frozen timestamp
        human_content = f"# Human v2 ({i})"
        await service.save_page(
            db_session,
            label_id=label.id,
            content_md=human_content,
            base_updated_at=None,
            user_id=user_id,
            now=clock.now,
        )

        result = await engine.apply_build(run.id, plan, outputs)
        if result.state != ReviewBuildState.SKIPPED:
            overwritten += 1
        _expire_pages(db_session)
        page = await db_session.get(ReviewPage, label.id)
        assert page is not None
        # the human edit must survive in every iteration
        assert page.content_md == human_content, (
            f"iteration {i}: the LLM build overwrote the human save "
            f"(state={result.state.value}, content={page.content_md!r})"
        )

    _expire_pages(db_session)
    pages = (await db_session.execute(select(ReviewPage))).scalars().all()
    assert len(pages) == ITERATIONS
    assert overwritten == 0, (
        f"{overwritten}/{ITERATIONS} builds overwrote a concurrent human save "
        "(the fingerprint missed the change under a frozen clock)"
    )
