"""API schemas for the queue and its controls (design §6.7, §11).

Consumed by the queue view. Queue items embed a :class:`~paperz.schemas.papers.PaperListItem`
so the view can render rows without a second fetch.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from paperz.contracts.domain import (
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
    current_step: str | None = None
    """Step currently running (a ``StepName`` value); None unless ``state == running``."""
    attempts: int = 0
    last_error: str | None = None
    position: int | None = None
    """1-based position among pending (queued) items, in claim order; None otherwise."""
    enqueued_by: UUID | None = None
    """User who enqueued the item; None for the system."""
    enqueued_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class QueueCounts(BaseModel):
    """Item counts for the queue view (design §6.7).

    ``by_state`` counts items in **every** state, including terminal ones (the UI shows the
    failed/done counts too).
    """

    by_state: dict[QueueItemState, int] = Field(default_factory=dict)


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
    """The next items in claim order (priority DESC, enqueued_at ASC, at most 50,
    with 1-based ``position``), followed by the ``parked`` and ``failed`` items (``position``
    None) so the queue view can offer resume/retry on them."""
    eta_seconds: float | None = None
    """Estimated remaining time for all pending items, from ``step_timings`` (design §6.7)."""
    estimated_cost_usd: float | None = None
    """Estimated remaining LLM cost (design §6.7): pending items x observed OA rate x median
    cost per processed paper from ``llm_usage``. Shown only, never blocks. ``None`` when no cost
    data exists yet."""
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
