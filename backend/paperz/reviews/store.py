"""Write primitives for review pages and revisions (design §4.5, §6.8; planning sprint 3 T34).

Every save of a review page — LLM build, human edit, restore — writes the ``review_pages`` row
**and** a ``review_page_revisions`` row, and publishes ``ReviewPageUpdated`` (the caller does, on
its own transaction). This module owns the row-level mechanics:

- :func:`lock_page` takes the page row's ``FOR UPDATE`` lock (inserting an empty row first when
  the label has no page yet), so a human save and an in-flight LLM build serialize on the same
  row;
- :func:`page_fingerprint` is what the LLM build reads when it starts and re-checks before saving:
  ``(updated_at, latest revision id)`` — if a human saved in between, the fingerprint changed and
  the LLM result is discarded (design §3: a human edit is never overwritten by a build);
- :func:`write_save` performs the save itself. ``updated_at`` / revision ``created_at`` are set
  explicitly from the caller's clock (not from ``now()``), so a frozen clock in tests makes the
  ordering deterministic and the race check reliable.
"""

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from paperz.contracts.labels import ReviewAuthor, ReviewTrigger
from paperz.models.labels import Label
from paperz.models.reviews import ReviewPage, ReviewPageRevision
from paperz.reviews.queries import pending_paper_count
from paperz.schemas.reviews import ReviewPageOut, ReviewRevisionOut, ReviewRevisionSummary

__all__ = [
    "fingerprint_matches",
    "latest_revision",
    "lock_page",
    "page_fingerprint",
    "page_out",
    "revision_count",
    "revision_out",
    "revision_summary",
    "write_save",
]

Clock = Callable[[], datetime]


async def lock_page(session: AsyncSession, label_id: UUID, now: datetime) -> ReviewPage:
    """The label's page row, locked ``FOR UPDATE`` for the rest of the transaction.

    When the label has no page yet, an empty row is inserted first with
    ``INSERT ... ON CONFLICT (label_id) DO NOTHING`` and then re-selected ``FOR UPDATE``: two
    concurrent first saves (a human PUT and an LLM apply) then serialize on the row instead of
    one of them crashing with a unique violation when the other commits first.
    """
    insert_stmt = pg_insert(ReviewPage).values(label_id=label_id, content_md="", updated_at=now)
    await session.execute(insert_stmt.on_conflict_do_nothing(index_elements=["label_id"]))
    page = (
        await session.execute(
            select(ReviewPage).where(ReviewPage.label_id == label_id).with_for_update()
        )
    ).scalar_one()
    # The INSERT may have expired the server-default columns (created_at, ...); load them so
    # callers can read the row's attributes from coroutines (async lazy loads are not allowed
    # outside the session's own await points).
    await session.refresh(page)
    return page


async def latest_revision(session: AsyncSession, label_id: UUID) -> ReviewPageRevision | None:
    """The newest revision of the page.

    ``review_page_revisions.id`` is a random UUID, so it cannot break ``created_at`` ties — under
    a frozen clock every save shares ``created_at``. Revisions are immutable, so the physical
    insertion order (``ctid``) is a deterministic tiebreak.
    """
    stmt = (
        select(ReviewPageRevision)
        .where(ReviewPageRevision.label_id == label_id)
        .order_by(ReviewPageRevision.created_at.desc(), text("ctid DESC"))
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def revision_count(session: AsyncSession, label_id: UUID) -> int:
    """How many revisions the page has — a monotonically increasing counter (every save adds
    exactly one), used as the race-check fingerprint component (order-independent)."""
    stmt = (
        select(func.count())
        .select_from(ReviewPageRevision)
        .where(ReviewPageRevision.label_id == label_id)
    )
    return int((await session.execute(stmt)).scalar_one())


async def page_fingerprint(session: AsyncSession, label_id: UUID) -> tuple[datetime | None, int]:
    """``(updated_at, revision count)`` of the page — what an LLM build records when it starts and
    re-checks before saving (see the module docstring). The count is monotonically increasing
    (every save writes exactly one revision), so the comparison is deterministic even when all
    saves share one frozen ``created_at``; ``updated_at`` is ``None`` when the label has no page
    yet."""
    page = await session.get(ReviewPage, label_id)
    return (
        page.updated_at if page is not None else None,
        await revision_count(session, label_id),
    )


def fingerprint_matches(
    at_plan: tuple[datetime | None, int], now: tuple[datetime | None, int]
) -> bool:
    """Whether the page is unchanged since the plan phase.

    The **revision count** is the primary change detector: every save (human or LLM) appends
    exactly one revision row, so any concurrent save increases it — deterministic even under a
    frozen clock, where all saves share one ``created_at`` and ``updated_at``. ``updated_at`` is
    compared as well when the page already existed at plan time (the build "read the page's
    updated_at when it started"); when there was no page yet, the placeholder row
    :func:`lock_page` inserts on save must not count as a change.
    """
    if at_plan[1] != now[1]:
        return False
    return not (at_plan[0] is not None and at_plan[0] != now[0])


async def write_save(
    session: AsyncSession,
    *,
    label_id: UUID,
    content_md: str,
    author: ReviewAuthor,
    user_id: UUID | None,
    trigger: ReviewTrigger,
    model: str | None,
    now: datetime,
    change_summary: str | None = None,
    page: ReviewPage | None = None,
) -> tuple[ReviewPage, ReviewPageRevision]:
    """Write one save: lock the page row (unless an already-locked ``page`` is passed), update it
    and append the revision row. Returns both.

    ``author = llm`` sets ``updated_by_llm`` (and clears the user id); ``author = user`` sets
    ``updated_by_user_id``. ``updated_at`` is set explicitly to ``now`` so concurrent saves are
    ordered by the caller's clock, not by the transaction-stable ``now()``. ``change_summary``
    (T48) is stored on the revision for LLM builds only — human saves, restores and merges leave
    it ``NULL``.
    """
    if page is None:
        page = await lock_page(session, label_id, now)
    page.content_md = content_md
    page.updated_at = now
    # The column's onupdate=now() would fire when the assigned value equals the loaded one (a
    # freshly inserted page); force our clock's value into the UPDATE so saves are ordered by the
    # caller's clock, never by the transaction-stable now().
    flag_modified(page, "updated_at")
    if author == ReviewAuthor.LLM:
        page.updated_by_llm = True
        page.updated_by_user_id = None
    else:
        page.updated_by_llm = False
        page.updated_by_user_id = user_id
    revision = ReviewPageRevision(
        label_id=label_id,
        content_md=content_md,
        author=author,
        user_id=user_id if author == ReviewAuthor.USER else None,
        trigger=trigger,
        model=model if author == ReviewAuthor.LLM else None,
        change_summary=change_summary if author == ReviewAuthor.LLM else None,
        created_at=now,
    )
    session.add(revision)
    await session.flush()
    # Same as in lock_page: load the server-default columns (id, created_at) so callers can read
    # them from coroutines.
    await session.refresh(page)
    await session.refresh(revision)
    return page, revision


def revision_summary(revision: ReviewPageRevision) -> ReviewRevisionSummary:
    return ReviewRevisionSummary(
        id=revision.id,
        label_id=revision.label_id,
        author=revision.author,
        user_id=revision.user_id,
        trigger=revision.trigger,
        model=revision.model,
        change_summary=revision.change_summary,
        created_at=revision.created_at,
    )


def revision_out(revision: ReviewPageRevision) -> ReviewRevisionOut:
    return ReviewRevisionOut(
        **revision_summary(revision).model_dump(), content_md=revision.content_md
    )


async def page_out(session: AsyncSession, label: Label, page: ReviewPage | None) -> ReviewPageOut:
    """The API view of a page. A label without a page yet (R2: pages exist only when requested)
    renders as an empty page with ``has_page = false`` whose ``pending_papers`` is its paper
    count."""
    built_through = page.built_through if page is not None else None
    pending = await pending_paper_count(session, label.id, built_through)
    if page is None:
        return ReviewPageOut(
            label_id=label.id,
            has_page=False,
            content_md="",
            updated_at=label.created_at,
            updated_by=ReviewAuthor.USER,
            updated_by_user_id=None,
            updated_by_model=None,
            last_built_at=None,
            built_through=None,
            last_full_build_at=None,
            papers_at_full_build=None,
            needs_full_rebuild=False,
            pending_papers=pending,
        )
    revision = await latest_revision(session, label.id)
    author = revision.author if revision is not None else ReviewAuthor.USER
    return ReviewPageOut(
        label_id=label.id,
        has_page=page.content_md.strip() != "" or page.last_built_at is not None,
        content_md=page.content_md,
        updated_at=page.updated_at,
        updated_by=author,
        updated_by_user_id=page.updated_by_user_id,
        updated_by_model=revision.model if revision is not None else None,
        last_built_at=page.last_built_at,
        built_through=page.built_through,
        last_full_build_at=page.last_full_build_at,
        papers_at_full_build=page.papers_at_full_build,
        needs_full_rebuild=page.needs_full_rebuild,
        pending_papers=pending,
    )
