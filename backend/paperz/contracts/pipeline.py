"""Paper pipeline and queue contract (design §5, §6.7).

Producers: ``paperz.queue`` (dispatcher, ``Enqueuer`` and ``EventPublisher`` implementations),
``paperz.pipeline`` (runner and steps).
Consumers: the steps, the API (enqueue) and the upsert/merge logic (queue-aware merges).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, QueueItemKind
from paperz.contracts.events import Event


class StepName(StrEnum):
    RESOLVE = "resolve"
    PDF_SEARCH = "pdf_search"
    PARSE = "parse"
    ANALYZE = "analyze"
    EXPLORE = "explore"


PIPELINE_ORDER: tuple[StepName, ...] = (
    StepName.RESOLVE,
    StepName.PDF_SEARCH,
    StepName.PARSE,
    StepName.ANALYZE,
    StepName.EXPLORE,
)
"""Steps in execution order."""

STEP_PAPER_STATUS: Mapping[StepName, PaperStatus] = {
    StepName.RESOLVE: PaperStatus.RESOLVING,
    StepName.PDF_SEARCH: PaperStatus.PDF_SEARCH,
    StepName.PARSE: PaperStatus.PARSING,
    StepName.ANALYZE: PaperStatus.ANALYZING,
    StepName.EXPLORE: PaperStatus.EXPLORING,
}
"""Paper status the runner sets while a step is running."""

DEFAULT_START_STEP: Mapping[QueueItemKind, StepName] = {
    QueueItemKind.PROCESS: StepName.RESOLVE,
    QueueItemKind.REPROCESS: StepName.RESOLVE,
    QueueItemKind.RESUME_AFTER_PDF: StepName.PARSE,
}
"""Where a queue item starts when it has no explicit ``start_step``."""


class Priority:
    """Queue priorities, higher first (design §6.7)."""

    USER_ADDED = 100
    RESUME_AFTER_PDF = 90
    MANUAL_REPROCESS = 80
    IMPORT = 50

    @staticmethod
    def exploration(depth: int) -> int:
        """Depth 1 -> 40, depth 2 -> 30."""
        return 50 - 10 * depth


MAX_ATTEMPTS = 3
"""Failed steps are retried this many times in total before the item becomes ``failed``."""


StepOutcome = Literal["continue", "park", "done", "defer"]


@dataclass(frozen=True)
class StepResult:
    """What the runner does after a step returns.

    - ``continue``: mark the step completed, run the next one.
    - ``park``: stop; the item becomes ``parked`` (e.g. ``needs_pdf``). It only comes back through
      a new queue item (e.g. ``resume_after_pdf``).
    - ``done``: stop successfully, skipping the remaining steps (e.g. nothing to explore).
    - ``defer``: put the item back to ``queued`` with ``not_before = now + delay_s``, **without**
      consuming an attempt. Used when a source is unavailable.

    Raising an exception means failure: retried with backoff up to ``MAX_ATTEMPTS``.
    """

    outcome: StepOutcome
    reason: str | None = None
    delay_s: float | None = None

    @classmethod
    def proceed(cls) -> "StepResult":
        return cls("continue")

    @classmethod
    def park(cls, reason: str) -> "StepResult":
        return cls("park", reason=reason)

    @classmethod
    def done(cls, reason: str | None = None) -> "StepResult":
        return cls("done", reason=reason)

    @classmethod
    def defer(cls, delay_s: float, reason: str) -> "StepResult":
        return cls("defer", reason=reason, delay_s=delay_s)


class Enqueuer(Protocol):
    """Adds work to the paper queue. Implemented by ``paperz.queue.enqueue.PgEnqueuer``.

    If a non-terminal item already exists for ``paper_id``, it is updated instead (max priority,
    min depth) and its id returned -- callers never create duplicates. Runs inside the caller's
    transaction.
    """

    async def __call__(
        self,
        *,
        paper_id: UUID,
        kind: QueueItemKind,
        priority: int,
        depth: int,
        exploration_run_id: UUID | None,
        enqueued_by: UUID | None,
        start_step: StepName | None = None,
    ) -> UUID:
        """``enqueued_by``: user id, or ``None`` for the system (exploration)."""
        ...


class EventPublisher(Protocol):
    """Publishes an event on ``paperz_events`` (delivered on transaction commit)."""

    async def __call__(self, event: Event) -> None: ...


@dataclass
class StepContext:
    """Everything a step needs about the current queue item.

    The runner opens ``session`` in a transaction per step and commits it together with the
    ``papers.last_completed_step`` update; **steps must not commit or roll back themselves**.
    Steps receive their collaborators (source clients, blob store, ...) through their
    constructor, not through the context.
    """

    paper_id: UUID
    queue_item_id: UUID
    kind: QueueItemKind
    depth: int
    exploration_run_id: UUID | None
    session: AsyncSession
    enqueue: Enqueuer
    publish: EventPublisher


class Step(Protocol):
    """One idempotent pipeline step: running it twice must leave the same state as once."""

    name: StepName

    async def run(self, ctx: StepContext) -> StepResult: ...
