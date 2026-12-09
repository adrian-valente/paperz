"""Postgres implementation of the :class:`~paperz.contracts.pipeline.Enqueuer` contract.

The invariant "at most one non-terminal item per paper" is enforced by the partial unique index
``uq_queue_items_open_paper`` (``queue_items.paper_id WHERE state IN ('queued','running',
'parked')``). Enqueueing is a single atomic statement:

- **insert** when the paper has no non-terminal item — a fresh run, so the paper's
  ``last_completed_step`` is reset (the new item starts from its own ``start_step``);
- **update** on conflict: ``priority = max(old, new)``, ``depth = min(old, new)``, the new
  ``kind`` / ``start_step`` win, and the new ``steps`` / ``enqueued_by`` win unless they are
  ``NULL`` (then the existing values are kept). ``exploration_run_id`` is
  kept while the existing run is still ``active`` (COALESCE); once it is not active anymore
  the new value wins — including ``NULL``, so a manual re-add of a paper whose run was
  cancelled clears the dead run and makes the item claimable again. A
  **parked** item is reactivated (``state = 'queued'``, attempts/error/backoff cleared) — e.g.
  ``resume_after_pdf`` for a ``needs_pdf`` paper reuses the parked row instead of inserting a
  duplicate. A queued/running item keeps its state: bumping the priority of a running item must
  not demote it to queued.

Because ``INSERT ... ON CONFLICT DO UPDATE`` takes the row lock inside one statement, concurrent
enqueues of the same paper from the API and the worker serialize on the index and never create
duplicates.

``enqueued_at`` is set to ``clock_timestamp()`` (not the default ``now()``) because ``now()`` is
stable within a transaction and exploration enqueues dozens of items in one step transaction —
``clock_timestamp()`` keeps the FIFO order meaningful.

Everything runs inside the caller's transaction (the session passed to the constructor), and a
``queue.item`` event is published on the same transaction, so it is delivered on commit.
"""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import QueueItemKind, QueueItemState
from paperz.contracts.events import QueueItemChanged
from paperz.contracts.pipeline import EventPublisher, StepName
from paperz.queue.events import PgEventPublisher

ENQUEUE_SQL = text(
    """
    INSERT INTO queue_items
        (paper_id, kind, steps, priority, depth, exploration_run_id,
         state, start_step, attempts, enqueued_by, enqueued_at)
    VALUES
        (:paper_id, CAST(:kind AS queue_item_kind), CAST(:steps AS step_name[]), :priority,
         :depth, :exploration_run_id, 'queued'::queue_item_state,
         CAST(:start_step AS step_name), 0, :enqueued_by, clock_timestamp())
    ON CONFLICT (paper_id) WHERE state IN ('queued', 'running', 'parked')
    DO UPDATE SET
        priority = GREATEST(queue_items.priority, EXCLUDED.priority),
        depth = LEAST(queue_items.depth, EXCLUDED.depth),
        kind = EXCLUDED.kind,
        start_step = EXCLUDED.start_step,
        steps = COALESCE(EXCLUDED.steps, queue_items.steps),
        -- Keep the existing run while it is active (e.g. a system re-enqueue must not detach
        -- an item from its live exploration run). Once the run is no longer active (paused,
        -- cancelled, done), the new value wins — including NULL, so a user re-add clears the
        -- dead run and the item becomes claimable again (the claim filter skips items of
        -- non-active runs).
        exploration_run_id = CASE
            WHEN queue_items.exploration_run_id IS NOT NULL AND EXISTS (
                SELECT 1 FROM exploration_runs er
                WHERE er.id = queue_items.exploration_run_id AND er.state = 'active'
            )
            THEN COALESCE(EXCLUDED.exploration_run_id, queue_items.exploration_run_id)
            ELSE EXCLUDED.exploration_run_id
        END,
        enqueued_by = COALESCE(EXCLUDED.enqueued_by, queue_items.enqueued_by),
        state = CASE WHEN queue_items.state = 'parked'
                     THEN 'queued'::queue_item_state ELSE queue_items.state END,
        attempts = CASE WHEN queue_items.state = 'parked'
                        THEN 0 ELSE queue_items.attempts END,
        last_error = CASE WHEN queue_items.state = 'parked'
                          THEN NULL ELSE queue_items.last_error END,
        not_before = CASE WHEN queue_items.state = 'parked'
                          THEN NULL ELSE queue_items.not_before END,
        current_step = CASE WHEN queue_items.state = 'parked'
                            THEN NULL ELSE queue_items.current_step END,
        started_at = CASE WHEN queue_items.state = 'parked'
                          THEN NULL ELSE queue_items.started_at END,
        finished_at = CASE WHEN queue_items.state = 'parked'
                           THEN NULL ELSE queue_items.finished_at END,
        heartbeat_at = CASE WHEN queue_items.state = 'parked'
                            THEN NULL ELSE queue_items.heartbeat_at END
    RETURNING id, state, priority, (xmax = 0) AS inserted
    """
)

#: Reset the paper's pipeline progress when a brand-new item is inserted (fresh run). On the
#: conflict path the existing item keeps the paper's ``last_completed_step`` (crash recovery).
RESET_PROGRESS_SQL = text("UPDATE papers SET last_completed_step = NULL WHERE id = :paper_id")


def _steps_param(steps: list[StepName] | None) -> list[str] | None:
    """asyncpg encodes array params as real arrays, so pass the values as a list (the SQL casts
    the text[] to ``step_name[]``)."""
    if steps is None:
        return None
    return [step.value for step in steps]


class PgEnqueuer:
    """:class:`Enqueuer` backed by ``queue_items``; runs in the caller's transaction.

    ``publish`` defaults to a :class:`PgEventPublisher` on the same session, so the
    ``queue.item`` event is delivered exactly when the enqueue commits.
    """

    def __init__(self, session: AsyncSession, publish: EventPublisher | None = None) -> None:
        self._session = session
        self._publish: EventPublisher = publish or PgEventPublisher(session)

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
        steps: list[StepName] | None = None,
    ) -> UUID:
        """Enqueue (or update) the paper's non-terminal item; returns the item id."""
        result = await self._session.execute(
            ENQUEUE_SQL,
            {
                "paper_id": paper_id,
                "kind": kind.value,
                "steps": _steps_param(steps),
                "priority": priority,
                "depth": depth,
                "exploration_run_id": exploration_run_id,
                "start_step": start_step.value if start_step is not None else None,
                "enqueued_by": enqueued_by,
            },
        )
        row = result.one()
        item_id: UUID = row.id
        state = QueueItemState(row.state)
        item_priority: int = row.priority
        inserted: bool = row.inserted
        if inserted:
            # A brand-new item means a fresh pipeline run for this paper.
            await self._session.execute(RESET_PROGRESS_SQL, {"paper_id": paper_id})
        await self._publish(
            QueueItemChanged(
                item_id=item_id, paper_id=paper_id, state=state, priority=item_priority
            )
        )
        return item_id
