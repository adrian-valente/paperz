"""Live literature review pages and their build runs (design §4.5, §6.8, §9.5;
planning/2026-11-30-sprint-3.md T29; migration 0012).

Producer: T34 (the review engine) writes ``review_pages`` (one row per label, created on the
first save), ``review_page_revisions`` (every save, human or LLM, is kept — design §6.8 "last
write wins, revisions give undo") and ``review_build_runs`` (one row per nightly run or manual
rebuild, with the cost). Consumers: T33/T34's API, T35's label page UI.

- ``review_pages.label_id`` is the PK and FK to ``labels`` (CASCADE: deleting a label deletes its
  page); ``built_through`` is the watermark — papers labelled before it are covered by the page
  (design §4.5) — and ``needs_full_rebuild`` is set by a merge or by the doubling rule.
- ``review_page_revisions.user_id`` is ``SET NULL`` on user deletion (the revision survives);
  ``author`` says llm vs user. ``review_build_runs`` deliberately has **no FK to labels**: one run
  covers many labels.
- Citations in ``content_md`` use ``[@citation_key]``; unknown keys are stripped and logged by
  T34. The Markdown renders with hover cards linking to the papers (design §6.8, §9.5).
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, Numeric, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.labels import ReviewAuthor, ReviewTrigger
from paperz.models import Base
from paperz.models.enums import review_author, review_trigger


class ReviewPage(Base):
    """design §4.5 ``review_pages``: the live review page of one label (``label_id`` is the PK).

    ``updated_by_user_id`` / ``updated_by_llm`` record who last saved the page (a save is always a
    ``review_page_revisions`` row). ``last_built_at`` / ``built_through`` are the build watermark
    (papers labelled before ``built_through`` are covered); ``last_full_build_at`` /
    ``papers_at_full_build`` back the automatic full rebuild when the paper count doubled since
    the last full build; ``needs_full_rebuild`` is set by a merge or a rename (design §9.5).
    """

    __tablename__ = "review_pages"

    label_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("labels.id", ondelete="CASCADE"), primary_key=True
    )
    content_md: Mapped[str] = mapped_column(Text, server_default="")
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    updated_by_llm: Mapped[bool] = mapped_column(Boolean, server_default="false")
    last_built_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Watermark: papers labelled (or relabelled) before this are covered by the current page.
    built_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_full_build_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    papers_at_full_build: Mapped[int | None] = mapped_column(Integer)
    needs_full_rebuild: Mapped[bool] = mapped_column(Boolean, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ReviewPageRevision(Base):
    """design §4.5 ``review_page_revisions``: one row per save of a review page, human or LLM
    (design §6.8: last write wins, but every save is kept, giving history, diff and restore).

    Rows are immutable (only ``created_at``, like ``llm_cache``). ``trigger`` says why the revision
    was written (nightly / manual / auto_full / merge / edit / restore); ``model`` is set for LLM
    saves. ``user_id`` is ``SET NULL`` on user deletion — the revision (and its author kind)
    survives. ``change_summary`` (T48, migration 0017) is the LLM build's own 2-4 sentence summary
    of what the revision changed, stored for LLM saves and shown in the revision list; ``NULL``
    for human saves, restores and merges.
    """

    __tablename__ = "review_page_revisions"
    __table_args__ = (Index("ix_review_page_revisions_label_created", "label_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    label_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("labels.id", ondelete="CASCADE"))
    content_md: Mapped[str] = mapped_column(Text)
    author: Mapped[ReviewAuthor] = mapped_column(review_author)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    trigger: Mapped[ReviewTrigger] = mapped_column(review_trigger)
    model: Mapped[str | None] = mapped_column(Text)
    change_summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReviewBuildRun(Base):
    """Migration 0012: one row per review build run — a whole nightly run or one manual rebuild —
    with the outcome and cost (design §6.7 "other work", §6.8; the admin page shows the last and
    next run, labels pending and the last run's cost).

    No FK to labels: a run covers many labels (``labels_built`` / ``labels_failed`` count them).
    ``error`` holds the run-level failure, if any.
    """

    __tablename__ = "review_build_runs"
    __table_args__ = (Index("ix_review_build_runs_started_at", "started_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    trigger: Mapped[ReviewTrigger] = mapped_column(review_trigger)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    labels_built: Mapped[int] = mapped_column(Integer, server_default="0")
    labels_failed: Mapped[int] = mapped_column(Integer, server_default="0")
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
