"""The paper-queue dispatcher (design §6.7; T6).

One dispatcher loop per worker process. Each iteration:

1. (startup and periodically) **reclaim stale ``running`` items**: rows whose ``heartbeat_at``
   is older than ``stale_heartbeat_s`` belong to a dead process — reset them to ``queued`` so
   they resume from ``papers.last_completed_step`` (crash recovery);
2. **claim** the next ``queued`` item, if the queue is not paused and fewer than
   ``queue_state.concurrency`` items are ``running``.

Claiming is safe across processes: the claimer takes a transaction-level **advisory lock**
(``pg_advisory_xact_lock``), then counts ``running`` rows and claims with
``SELECT ... FOR UPDATE SKIP LOCKED`` in the same transaction, so two dispatchers can never
both see "0 running" and both claim. ``queue_state`` is read with ``FOR UPDATE`` under the same
lock, which also serializes against ``pause``/``resume`` (they lock the same row).

While an item runs, a heartbeat task refreshes ``heartbeat_at`` every
``heartbeat_interval_s`` (10 s by default); a live process therefore always has a fresh
heartbeat, and only crashed processes get reclaimed.

Pause semantics: the loop stops claiming when ``queue_state.paused`` is set; the running item
finishes its **current step** and is then put back to ``queued`` by the runner (see
``Pipeline.run_item``'s ``should_continue`` callback).
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import QueueItemState
from paperz.contracts.events import QueueItemChanged
from paperz.models.queue import QueueItem, QueueState
from paperz.pipeline.base import Pipeline, reset_paper_to_queued
from paperz.queue.events import PgEventPublisher

logger = logging.getLogger("paperz.queue.dispatcher")

#: Advisory-lock key serializing claim/recovery across dispatcher processes (any fixed int).
CLAIM_LOCK_KEY = 0x7061706572_7A71  # "paperzq"

CLAIM_SQL = text(
    """
    WITH next AS (
        SELECT qi.id
        FROM queue_items qi
        LEFT JOIN exploration_runs er ON er.id = qi.exploration_run_id
        WHERE qi.state = 'queued'
          AND (qi.not_before IS NULL OR qi.not_before <= now())
          AND (qi.exploration_run_id IS NULL OR er.state = 'active')
        ORDER BY qi.priority DESC, qi.depth ASC, qi.enqueued_at ASC
        LIMIT 1
        FOR UPDATE OF qi SKIP LOCKED
    )
    UPDATE queue_items qi
    SET state = 'running',
        started_at = clock_timestamp(),
        heartbeat_at = now(),
        current_step = NULL,
        not_before = NULL
    WHERE qi.id IN (SELECT id FROM next)
    RETURNING qi.id, qi.paper_id, qi.priority, qi.started_at
    """
)

RECLAIM_SQL = text(
    """
    UPDATE queue_items
    SET state = 'queued',
        current_step = NULL,
        started_at = NULL,
        heartbeat_at = NULL,
        not_before = NULL
    WHERE id IN (
        SELECT id FROM queue_items
        WHERE state = 'running'
          AND (heartbeat_at IS NULL OR heartbeat_at < now() - make_interval(secs => :stale_s))
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id, paper_id, priority
    """
)
#: Recovery is non-blocking: rows locked by a live transaction (e.g. a transition of the
#: current owner) are skipped, so a recovery never stalls other dispatchers' claims while it
#: holds the advisory lock.

HEARTBEAT_SQL = text(
    """
    UPDATE queue_items SET heartbeat_at = now()
    WHERE id = :item_id AND state = 'running' AND started_at = :epoch
    """
)
#: The heartbeat only refreshes the item for the process that claimed it (claim epoch):
#: a deposed owner's heartbeat task then matches 0 rows and stops, so it cannot keep a
#: re-claimed item looking alive.

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    """App-side clock for loop bookkeeping only (never written to timestamp columns)."""
    return datetime.now(UTC)


@dataclass(frozen=True)
class DispatcherConfig:
    """Tunables; the production defaults match design §6.7 (heartbeat 10 s)."""

    poll_interval_s: float = 1.0
    """How long to wait when nothing is claimable."""
    heartbeat_interval_s: float = 10.0
    """Heartbeat cadence while an item runs (design §6.7: every 10 s)."""
    stale_heartbeat_s: float = 30.0
    """A ``running`` item with an older heartbeat belongs to a dead process: reclaim it."""
    recover_interval_s: float = 10.0
    """How often the loop re-runs stale-``running`` recovery."""
    claim_lock_key: int = CLAIM_LOCK_KEY


@dataclass
class Dispatcher:
    """Claims queue items and runs them through the pipeline, one at a time per process."""

    sessionmaker: async_sessionmaker[AsyncSession]
    pipeline: Pipeline
    config: DispatcherConfig = field(default_factory=DispatcherConfig)
    clock: Clock = utcnow
    #: Claim epoch (``started_at``) of the items this process most recently claimed, used as
    #: the fallback epoch for the heartbeat loop.
    claim_epochs: dict[UUID, datetime] = field(default_factory=dict)

    # -- recovery ---------------------------------------------------------------

    async def recover_stale_running(self) -> int:
        """Reset ``running`` items with a stale heartbeat to ``queued``; returns how many.

        Runs under the claim advisory lock so it cannot race a concurrent claim, uses the
        database clock (``now()``) so process clock skew cannot matter, and never blocks on a
        locked row (``FOR UPDATE SKIP LOCKED`` in the subquery).
        """
        async with self.sessionmaker() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": self.config.claim_lock_key},
            )
            result = await session.execute(RECLAIM_SQL, {"stale_s": self.config.stale_heartbeat_s})
            rows = result.all()
            publisher = PgEventPublisher(session)
            for row in rows:
                await reset_paper_to_queued(session, row.paper_id, publisher)
                await publisher(
                    QueueItemChanged(
                        item_id=row.id,
                        paper_id=row.paper_id,
                        state=QueueItemState.QUEUED,
                        priority=row.priority,
                    )
                )
        if rows:
            logger.warning(
                "reclaimed %d stale running item(s): %s", len(rows), [r.id for r in rows]
            )
        return len(rows)

    # -- claiming ---------------------------------------------------------------

    async def _queue_state(self, session: AsyncSession) -> QueueState:
        state = (
            await session.execute(
                select(QueueState).where(QueueState.id.is_(True)).with_for_update()
            )
        ).scalar_one()
        return state

    async def _claim(self) -> tuple[UUID, datetime] | None:
        """Claim the next claimable item; returns ``(item_id, started_at)`` — the claim's
        ``started_at`` is the ownership epoch the runner verifies at every transition — or
        None if nothing may be claimed now.

        Takes the claim advisory lock, checks ``paused`` and the ``running`` count against
        ``queue_state.concurrency``, and claims with ``FOR UPDATE SKIP LOCKED`` — all in one
        transaction, so concurrent dispatcher processes never over-claim.
        """
        async with self.sessionmaker() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": self.config.claim_lock_key},
            )
            qs = await self._queue_state(session)
            if qs.paused:
                return None
            running = (
                await session.execute(
                    select(func.count())
                    .select_from(QueueItem)
                    .where(QueueItem.state == QueueItemState.RUNNING)
                )
            ).scalar_one()
            if running >= qs.concurrency:
                return None
            result = await session.execute(CLAIM_SQL)
            row = result.one_or_none()
            if row is None:
                return None
            await PgEventPublisher(session)(
                QueueItemChanged(
                    item_id=row.id,
                    paper_id=row.paper_id,
                    state=QueueItemState.RUNNING,
                    priority=row.priority,
                )
            )
            claimed_id: UUID = row.id
            claim_epoch: datetime = row.started_at
            self.claim_epochs[claimed_id] = claim_epoch
            return claimed_id, claim_epoch

    async def claim_next(self) -> UUID | None:
        """Claim the next claimable item; returns its id, or None if none may be claimed now."""
        claimed = await self._claim()
        return claimed[0] if claimed is not None else None

    # -- processing -------------------------------------------------------------

    async def process_claimed(
        self,
        item_id: UUID,
        *,
        should_continue: Callable[[], Awaitable[bool]] | None = None,
        claim_started_at: datetime | None = None,
    ) -> QueueItemState:
        """Run one claimed item through the pipeline, heartbeating while it runs.

        ``claim_started_at`` is the ``started_at`` written by the claim (the ownership epoch);
        when omitted it is read from the item. Between steps the runner also stops if the
        item's exploration run was cancelled (design §6.6).
        """
        stop_beat = asyncio.Event()
        epoch = claim_started_at if claim_started_at is not None else self.claim_epochs.get(item_id)
        beat = asyncio.create_task(self._heartbeat_loop(item_id, stop_beat, epoch))

        async def continue_with_run_check() -> bool:
            if should_continue is not None and not await should_continue():
                return False
            return await self._run_not_cancelled(item_id)

        try:
            return await self.pipeline.run_item(
                self.sessionmaker,
                item_id,
                should_continue=continue_with_run_check,
                claim_started_at=claim_started_at,
            )
        finally:
            stop_beat.set()
            await asyncio.gather(beat, return_exceptions=True)
            self.claim_epochs.pop(item_id, None)

    async def _run_not_cancelled(self, item_id: UUID) -> bool:
        """Whether the item's exploration run (if any) is not cancelled."""
        async with self.sessionmaker() as session:
            ok = (
                await session.execute(
                    text(
                        """
                        SELECT EXISTS(
                            SELECT 1 FROM queue_items qi
                            LEFT JOIN exploration_runs er ON er.id = qi.exploration_run_id
                            WHERE qi.id = :item_id AND qi.state = 'running'
                              AND (qi.exploration_run_id IS NULL OR er.state <> 'cancelled')
                        )
                        """
                    ),
                    {"item_id": item_id},
                )
            ).scalar_one()
            return bool(ok)

    async def _heartbeat_loop(
        self, item_id: UUID, stop: asyncio.Event, epoch: datetime | None = None
    ) -> None:
        """Refresh ``heartbeat_at`` every ``heartbeat_interval_s`` while the item runs.

        ``epoch`` is the claim's ``started_at``; when omitted, the epoch this dispatcher
        recorded for the item at claim time is used. The UPDATE only matches the item if it is
        still ``running`` **and** still owned by that claim, so a deposed owner's heartbeat
        cannot refresh a re-claimed item (rowcount 0 also stops the loop: the item finished,
        was dropped, or was reclaimed).
        """
        if epoch is None:
            epoch = self.claim_epochs.get(item_id)
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.config.heartbeat_interval_s)
                return
            except TimeoutError:
                pass
            try:
                async with self.sessionmaker() as session, session.begin():
                    result = await session.execute(
                        HEARTBEAT_SQL, {"item_id": item_id, "epoch": epoch}
                    )
                    cursor = cast("CursorResult[Any]", result)
                    if cursor.rowcount == 0:
                        return  # no longer running, or no longer ours (reclaimed)
            except Exception:
                logger.exception("heartbeat failed for item %s", item_id)

    async def is_paused(self) -> bool:
        async with self.sessionmaker() as session:
            return bool((await session.execute(select(QueueState.paused))).scalar_one())

    async def run_once(
        self, *, should_continue: Callable[[], Awaitable[bool]] | None = None
    ) -> bool:
        """Claim and fully process at most one item; returns whether an item was claimed."""
        claimed = await self._claim()
        if claimed is None:
            return False
        item_id, claim_started_at = claimed
        await self.process_claimed(
            item_id, should_continue=should_continue, claim_started_at=claim_started_at
        )
        return True

    async def run(self, stop: asyncio.Event) -> None:
        """Dispatcher loop until ``stop`` is set.

        On stop the loop exits between steps: the running item finishes its current step and is
        requeued (the runner's ``should_continue``), so a restart resumes it from
        ``papers.last_completed_step``.
        """
        await self._safe_recover()
        last_recover = self.clock()
        logger.info(
            "dispatcher started (poll=%.1fs, heartbeat=%.1fs)",
            self.config.poll_interval_s,
            self.config.heartbeat_interval_s,
        )
        while not stop.is_set():
            if (self.clock() - last_recover).total_seconds() >= self.config.recover_interval_s:
                await self._safe_recover()
                last_recover = self.clock()

            async def should_continue() -> bool:
                return not stop.is_set() and not await self.is_paused()

            try:
                if await self.run_once(should_continue=should_continue):
                    continue
            except Exception:
                # Transient failure (e.g. the database blipped): the item stays ``running``
                # with a heartbeat that stops refreshing, so stale recovery requeues it and a
                # later iteration resumes it from ``papers.last_completed_step``.
                logger.exception("dispatcher iteration failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self.config.poll_interval_s)
        logger.info("dispatcher stopped")

    async def _safe_recover(self) -> None:
        try:
            await self.recover_stale_running()
        except Exception:
            logger.exception("stale-running recovery failed")
