"""Review finding: is a human-REMOVED paper still "labelled" for the review engine?

``paper_labels`` semantics (``paperz.models.labels``, binding for T32/T33/T34): a human removal
writes a ``source=human, rejected=true`` row and the LLM row is KEPT next to it (rejected=false)
so the UI can show "LLM suggested, you removed". The pair (paper, label) is therefore effectively
removed, and T34's selection/builds must exclude the whole pair — not just the rejected row.

These tests put a paper in exactly that production state (llm row + rejected human row) and check
that the paper does not make the label pending, is not counted as pending, and does not reach the
review prompt.
"""

from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import LlmTask
from paperz.contracts.fakes import FakeLlmClient
from paperz.contracts.labels import PaperLabelSource, ReviewBuildMode, ReviewTrigger
from paperz.models.labels import Label
from paperz.models.papers import Paper
from paperz.reviews.engine import ReviewEngine
from paperz.reviews.queries import (
    label_paper_rows,
    pending_label_count,
    pending_labels,
    pending_paper_count,
)
from tests.test_t34_support import (
    FROZEN_NOW,
    add_paper_label,
    make_label,
    make_page,
    make_paper,
    make_pool,
    make_run,
    make_summary,
    prompt_texts,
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


async def _removed_paper_setup(
    db_session: AsyncSession, *, with_page: bool = False
) -> tuple[Label, Paper]:
    """One label, one paper in the post-removal state: llm row (kept, rejected=false) + human
    rejected row, both at FROZEN_NOW."""
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, "removed-paper")
    paper = await make_paper(db_session, "gone1", title="Removed paper")
    await make_summary(db_session, paper)
    await add_paper_label(db_session, paper, label, at=FROZEN_NOW)  # the kept llm row
    await add_paper_label(
        db_session, paper, label, source=PaperLabelSource.HUMAN, rejected=True, at=FROZEN_NOW
    )
    if with_page:
        await make_page(db_session, label, built_through=FROZEN_NOW - timedelta(hours=1))
    return label, paper


async def test_human_removed_paper_does_not_make_the_label_pending(
    db_session: AsyncSession,
) -> None:
    await _removed_paper_setup(db_session)
    assert await pending_labels(db_session) == []
    assert await pending_label_count(db_session) == 0


async def test_human_removed_paper_is_not_counted_as_pending_papers(
    db_session: AsyncSession,
) -> None:
    label, _paper = await _removed_paper_setup(db_session, with_page=True)
    # built_through is an hour before the rows: the llm row alone would count as pending
    assert await pending_paper_count(db_session, label.id, FROZEN_NOW - timedelta(hours=1)) == 0


async def test_human_removed_paper_is_not_in_label_paper_rows(db_session: AsyncSession) -> None:
    label, _paper = await _removed_paper_setup(db_session)
    assert await label_paper_rows(db_session, label.id) == []


async def test_human_removed_paper_is_not_sent_to_the_llm(
    db_session: AsyncSession, engine: ReviewEngine, llm: FakeLlmClient
) -> None:
    """A second, still-labelled paper makes the label pending; the removed paper must not appear
    in the incremental prompt next to it."""
    label, _removed = await _removed_paper_setup(db_session)
    kept = await make_paper(db_session, "kept1", title="Kept paper")
    await make_summary(db_session, kept)
    await add_paper_label(db_session, kept, label, at=FROZEN_NOW)

    run = await make_run(db_session, ReviewTrigger.NIGHTLY)
    result = await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.NIGHTLY, requested_mode=ReviewBuildMode.INCREMENTAL
    )
    assert result.state.value == "done"
    prompt = prompt_texts(llm, LlmTask.REVIEW_UPDATE)[0]
    assert "[@kept1]" in prompt
    assert "[@gone1]" not in prompt
    assert "Removed paper" not in prompt
