"""R2 tests: merges never create a review page out of nothing (opt-in pages).

- merge X into Y when **neither** has a page: no ``review_pages`` row appears for Y (nor a
  revision, nor an event) — Y gets a page only when the user explicitly builds one;
- merge when **both** have pages: Y keeps its own content, X's page is appended to Y's revision
  history (trigger ``merge``) and Y is flagged ``needs_full_rebuild`` (the flag takes effect on
  Y's next *manual* update — nothing runs automatically);
- the source-page-into-target-without-page path (Y inherits X's content as its page) is covered by
  ``test_t33_service.py::test_merge_source_page_becomes_target_page_when_target_has_none`` and
  ``test_t33_api.py``'s merge test.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.events import ReviewPageUpdated
from paperz.contracts.labels import ReviewAuthor, ReviewTrigger
from paperz.labels import service
from paperz.models.reviews import ReviewPage, ReviewPageRevision
from tests.test_t33_service import (
    FakePublisher,
    make_label,
    make_paper,
    make_paper_label,
    make_pool,
    make_review_page,
    make_user,
)

pytestmark = pytest.mark.db


async def test_merge_without_source_page_creates_no_page_row(
    db_session: AsyncSession,
) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    x = await make_label(db_session, pool, "X")
    y = await make_label(db_session, pool, "Y")
    paper = await make_paper(db_session)
    await make_paper_label(db_session, paper, x, confidence=0.9)
    publisher = FakePublisher()

    await service.merge_label(db_session, x.id, y.id, user.id, publish=publisher)

    # No page row for Y (or X), no revision, no review event: nothing creates a page implicitly.
    assert await db_session.get(ReviewPage, y.id) is None
    assert await db_session.get(ReviewPage, x.id) is None
    revisions = (await db_session.execute(select(ReviewPageRevision))).scalars().all()
    assert revisions == []
    assert not [e for e in publisher.events if isinstance(e, ReviewPageUpdated)]


async def test_merge_with_both_pages_keeps_target_content_appends_history_and_flags(
    db_session: AsyncSession,
) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    x = await make_label(db_session, pool, "X")
    y = await make_label(db_session, pool, "Y")
    await make_review_page(db_session, x, content_md="# X review")
    await make_review_page(db_session, y, content_md="# Y review", needs_full_rebuild=False)
    publisher = FakePublisher()

    await service.merge_label(db_session, x.id, y.id, user.id, publish=publisher)

    y_page = await db_session.get(ReviewPage, y.id)
    await db_session.refresh(y_page)
    assert y_page is not None
    assert y_page.content_md == "# Y review"  # Y's own page is not rewritten by the merge
    assert y_page.needs_full_rebuild is True  # full rebuild on the next manual update
    revisions = (
        (
            await db_session.execute(
                select(ReviewPageRevision)
                .where(ReviewPageRevision.label_id == y.id)
                .order_by(ReviewPageRevision.created_at)
            )
        )
        .scalars()
        .all()
    )
    assert len(revisions) == 1
    assert revisions[0].content_md == "# X review"
    assert revisions[0].trigger == ReviewTrigger.MERGE
    assert revisions[0].author == ReviewAuthor.USER
    assert revisions[0].user_id == user.id
    assert len(publisher.events) == 1
    assert isinstance(publisher.events[0], ReviewPageUpdated)
    assert publisher.events[0].label_id == y.id


async def test_merge_with_source_page_only_creates_target_page_flagged_for_rebuild(
    db_session: AsyncSession,
) -> None:
    """X has a page, Y does not: Y's page becomes X's content (via a merge revision) and is
    flagged for a full rebuild on its next manual update."""
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    x = await make_label(db_session, pool, "X")
    y = await make_label(db_session, pool, "Y")
    await make_review_page(db_session, x, content_md="# X review")
    publisher = FakePublisher()

    await service.merge_label(db_session, x.id, y.id, user.id, publish=publisher)

    y_page = await db_session.get(ReviewPage, y.id)
    await db_session.refresh(y_page)
    assert y_page is not None
    assert y_page.content_md == "# X review"
    assert y_page.needs_full_rebuild is True
    revisions = (
        (
            await db_session.execute(
                select(ReviewPageRevision).where(ReviewPageRevision.label_id == y.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(revisions) == 1
    assert revisions[0].trigger == ReviewTrigger.MERGE
    assert revisions[0].content_md == "# X review"
