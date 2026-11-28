"""API schemas for the queue, its controls and exploration runs (design §6.7, §11).

Consumed by the queue view (T11). Queue items embed a :class:`~paperz.schemas.papers.PaperListItem`
so the view can render rows without a second fetch.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from paperz.contracts.domain import (
    ExplorationRunState,
    QueueItemKind,
    QueueItemState,
    SourceName,
)
from paperz.schemas.papers import PaperListItem


class QueueItemView(BaseModel):
    """One ``queue_items`` row as shown in the queue view."""

    id: UUID
    paper: PaperListItem
    kind: QueueItemKind
    state: QueueItemState
    priority: int
    depth: int
    current_step: str | None = None
    """Step currently running (a ``StepName`` value); None unless ``state == running``."""
    attempts: int = 0
    last_error: str | None = None
    position: int | None = None
    """1-based position among pending (queued) items, in claim order; None otherwise."""
    exploration_run_id: UUID | None = None
    enqueued_by: UUID | None = None
    """User who enqueued the item; None for system (exploration)."""
    enqueued_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class QueueCounts(BaseModel):
    """Item counts for the queue view (design §6.7 "counts by state and depth").

    ``by_state`` counts items in **every** state, including terminal ones (the UI shows the
    failed/done counts too); ``by_depth`` counts only the non-terminal (pending) items, by
    depth.
    """

    by_state: dict[QueueItemState, int] = Field(default_factory=dict)
    by_depth: dict[int, int] = Field(default_factory=dict)


class PausedSource(BaseModel):
    """A source whose circuit breaker is open (design §6.2); ``until`` is when it closes."""

    source: SourceName
    until: datetime | None = None


class QueueOverview(BaseModel):
    """``GET /queue``: global state, running item, counts, next items and ETA."""

    paused: bool
    paused_reason: str | None = None
    concurrency: int
    running: QueueItemView | None = None
    """The one item currently being processed, with its ``current_step`` and ``started_at``."""
    counts: QueueCounts = Field(default_factory=QueueCounts)
    next_items: list[QueueItemView] = Field(default_factory=list)
    """The next items in claim order (priority DESC, depth ASC, enqueued_at ASC, at most 50,
    with 1-based ``position``), followed by the ``parked`` and ``failed`` items (``position``
    None) so the queue view can offer resume/retry on them."""
    eta_seconds: float | None = None
    """Estimated remaining time for all pending items, from ``step_timings`` (design §6.7)."""
    estimated_cost_usd: float | None = None
    """Sprint 2 (T19 contract, design §6.7 "estimated remaining LLM cost"): pending items x
    observed OA rate x median cost per processed paper from ``llm_usage``. Shown only, never
    blocks. ``None`` until T22 computes it (and when no cost data exists yet)."""
    paused_sources: list[PausedSource] = Field(default_factory=list)


class QueuePauseRequest(BaseModel):
    reason: str | None = None


class QueueItemPatch(BaseModel):
    """``PATCH /queue/items/{id}`` body (design §11).

    - bump: set ``priority`` above the rest — the item runs next;
    - drop: set ``state: "cancelled"``;
    - retry (for ``failed`` items): send an empty body to re-enqueue at the original priority.
    """

    priority: int | None = None
    state: Literal["cancelled"] | None = None


class ExplorationRunCounts(BaseModel):
    """``exploration_runs.counts`` (design §4.6), kept up to date by the explore step (T7).

    The buckets partition ``discovered``: ``ready`` + ``needs_pdf`` + ``failed`` + ``queued`` +
    ``unexplored``. ``unexplored`` counts the run's papers that have no queue item and will not
    get one at the current max depth (reference stubs discovered beyond ``max_depth``) — they
    are discovered, but not pending work, so the UI's progress is
    ``(ready + needs_pdf + failed) / (discovered - unexplored)`` (C1).
    """

    discovered: int = 0
    queued: int = 0
    ready: int = 0
    needs_pdf: int = 0
    failed: int = 0
    unexplored: int = 0


class ExplorationRunView(BaseModel):
    """One ``exploration_runs`` row: a seed paper's reference exploration."""

    id: UUID
    seed_paper: PaperListItem
    max_depth: int
    state: ExplorationRunState
    started_at: datetime
    counts: ExplorationRunCounts = Field(default_factory=ExplorationRunCounts)


class ExplorationRunListResponse(BaseModel):
    items: list[ExplorationRunView]
    next_cursor: str | None = None
