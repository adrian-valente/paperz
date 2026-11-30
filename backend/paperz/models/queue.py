"""Exploration runs, the paper queue and step timings (design §4.6, §6.6, §6.7).

The dispatcher and runner are T6's job; this module only defines the tables, including the
columns T6 needs beyond design §4.6: ``queue_items.not_before`` (retry backoff),
``queue_items.heartbeat_at`` (liveness) and ``queue_items.start_step`` (where a kind of item
starts, see ``contracts.pipeline.DEFAULT_START_STEP``).
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import ExplorationRunState, QueueItemKind, QueueItemState
from paperz.contracts.pipeline import StepName
from paperz.models import Base
from paperz.models.enums import (
    analysis_substep,
    exploration_run_state,
    queue_item_kind,
    queue_item_state,
    step_name,
)


class ExplorationRun(Base):
    """design §4.6 ``exploration_runs``: one row per seed a user added (T8b creates it); T7
    keeps ``counts`` (discovered/queued/ready/needs_pdf/failed) up to date incrementally."""

    __tablename__ = "exploration_runs"
    __table_args__ = (Index("ix_exploration_runs_seed_paper_id", "seed_paper_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    seed_paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    max_depth: Mapped[int] = mapped_column(Integer)
    state: Mapped[ExplorationRunState] = mapped_column(
        exploration_run_state, server_default=ExplorationRunState.ACTIVE.value
    )
    counts: Mapped[dict[str, int]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class QueueItem(Base):
    """design §4.6/§6.7 ``queue_items`` plus T6's ``not_before``, ``heartbeat_at``, ``start_step``.

    Invariant: at most one **non-terminal** item per paper (``uq_queue_items_open_paper``),
    matching the ``Enqueuer`` contract — enqueueing a paper that already has a queued/running/
    parked item updates that item instead of inserting a duplicate.
    """

    __tablename__ = "queue_items"
    __table_args__ = (
        Index(
            "uq_queue_items_open_paper",
            "paper_id",
            unique=True,
            postgresql_where=text("state IN ('queued', 'running', 'parked')"),
        ),
        # Claim order of the dispatcher (design §6.7): priority DESC, depth ASC, FIFO.
        Index(
            "ix_queue_items_state_priority_depth_enqueued",
            "state",
            text("priority DESC"),
            "depth",
            "enqueued_at",
        ),
        Index("ix_queue_items_exploration_run_id", "exploration_run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    kind: Mapped[QueueItemKind] = mapped_column(
        queue_item_kind, server_default=QueueItemKind.PROCESS.value
    )
    # For kind=reprocess: the subset of pipeline steps to run (design §4.6). NULL = all steps.
    steps: Mapped[list[StepName] | None] = mapped_column(ARRAY(step_name))
    # T29 (sprint 3, migration 0012): for kind=reprocess, the subset of *analysis sub-steps* to
    # run (e.g. the labelling backfill enqueues ``[label]`` and never the other, possibly stale,
    # sub-steps). NULL = all sub-steps. Honoured by the analyze orchestrator (T32).
    analysis_substeps: Mapped[list[AnalysisSubstepName] | None] = mapped_column(
        ARRAY(analysis_substep)
    )
    priority: Mapped[int] = mapped_column(Integer, server_default="0")
    depth: Mapped[int] = mapped_column(Integer, server_default="0")
    exploration_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exploration_runs.id", ondelete="SET NULL")
    )
    state: Mapped[QueueItemState] = mapped_column(
        queue_item_state, server_default=QueueItemState.QUEUED.value
    )
    current_step: Mapped[StepName | None] = mapped_column(step_name)
    # Where this item starts (contracts.pipeline.DEFAULT_START_STEP when NULL).
    start_step: Mapped[StepName | None] = mapped_column(step_name)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    enqueued_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    enqueued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # T6: earliest time the item may be claimed again after a failed step (backoff).
    not_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # T6: liveness heartbeat while running (updated every ~10 s); stale running items are reset
    # to queued on worker startup.
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class QueueState(Base):
    """design §4.6 ``queue_state``: singleton row (``id`` is always ``true``), seeded by
    migration 0002 with ``paused=false, concurrency=1``."""

    __tablename__ = "queue_state"
    __table_args__ = (CheckConstraint("id = true", name="singleton"),)

    id: Mapped[bool] = mapped_column(Boolean, primary_key=True, server_default="true")
    paused: Mapped[bool] = mapped_column(Boolean, server_default="false")
    concurrency: Mapped[int] = mapped_column(Integer, server_default="1")
    paused_reason: Mapped[str | None] = mapped_column(Text)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class StepTiming(Base):
    """design §4.6 ``step_timings``: measured duration of one step execution, feeding the queue
    ETA (design §6.7: "median duration per paper from ``step_timings`` for the last 200
    papers", hence the ``paper_id`` link)."""

    __tablename__ = "step_timings"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    queue_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("queue_items.id", ondelete="SET NULL")
    )
    paper_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("papers.id", ondelete="SET NULL"))
    step: Mapped[StepName] = mapped_column(step_name)
    model: Mapped[str | None] = mapped_column(String(255))
    duration_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
