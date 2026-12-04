"""Pipeline runner for the frozen ``Step`` contract (design §5, §6.7; T6).

A :class:`Pipeline` is an ordered mapping of :class:`~paperz.contracts.pipeline.StepName` to
:class:`~paperz.contracts.pipeline.Step`. The runner executes one claimed queue item end to
end, **one transaction per step** (the contract: steps must not commit themselves; the runner
commits each step together with the ``papers.last_completed_step`` update, which is what makes
crash recovery resume mid-pipeline):

- ``continue`` → commit the step's changes, record ``last_completed_step`` and a
  ``step_timings`` row, run the next step;
- ``park`` → commit, item becomes ``parked`` (e.g. ``needs_pdf``);
- ``done`` → commit, item becomes ``done``, paper becomes ``ready`` — or stays ``needs_pdf``
  when the run left it without a PDF (:func:`terminal_paper_status`), so a reprocess of
  ``analyze`` on a parked paper does not unpark it; remaining steps skipped;
- ``defer`` / :class:`ServiceUnavailable` (sources, GROBID, LLM) → **rollback**, item back to
  ``queued`` with ``not_before = now + delay`` and **no attempt consumed**;
- :class:`PermanentStepError` → **rollback**, item ``failed`` immediately (no attempt consumed,
  no backoff): retrying cannot help, e.g. a publisher page that refuses automated access;
- exception → **rollback**, ``attempts += 1``; while ``attempts < MAX_ATTEMPTS`` the item goes
  back to ``queued`` with exponential backoff in ``not_before``, otherwise to ``failed`` with
  ``last_error`` (and the paper to ``failed``).

Which steps run for an item: the pipeline order starting at ``item.start_step`` (or
``DEFAULT_START_STEP[kind]``), but never before ``papers.last_completed_step + 1`` (crash
recovery), intersected with ``item.steps`` when the item carries a subset (``reprocess``). The
list is re-read at every step boundary, so a step may extend its own item's ``steps`` mid-run —
the parse step does this after a re-parse to schedule the ``embed`` sub-step in the same queue
item (T42).

**Ownership (claim epoch).** Every claim sets ``queue_items.started_at = now()``, so
``started_at`` doubles as an epoch token: :meth:`Pipeline.run_item` captures the item's
``started_at`` when it starts (or takes ``claim_started_at`` from the dispatcher's claim) and
re-verifies ``state == running AND started_at == epoch`` at **every** state transition. If
another process reclaimed the item (stale heartbeat) and re-claimed it, the epoch changed and the
old owner stops immediately, rolling back its in-flight step — a step can never be applied
twice by two owners.

**Locking.** The item row is locked only for the short transition transactions (``FOR UPDATE``
right before applying a result), never while ``step.run()`` executes, so the dispatcher's
heartbeat task can always refresh ``heartbeat_at`` mid-step (design §6.7: steps routinely take
tens of seconds). All timestamps the runner writes (``heartbeat_at``, ``not_before``,
``finished_at``, event ``started_at``) come from the **database clock** (``now()``), the same
clock the claim/recovery SQL compares against, so app/DB clock drift cannot skew liveness or
backoff.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import ArtifactKind, PaperStatus, PdfStatus, QueueItemState
from paperz.contracts.errors import ServiceUnavailable
from paperz.contracts.events import (
    PaperStatusChanged,
    QueueItemChanged,
    QueueStepChanged,
)
from paperz.contracts.pipeline import (
    DEFAULT_START_STEP,
    MAX_ATTEMPTS,
    PIPELINE_ORDER,
    STEP_PAPER_STATUS,
    Step,
    StepContext,
    StepName,
    StepResult,
)
from paperz.models.papers import Artifact, Paper
from paperz.models.queue import QueueItem, StepTiming
from paperz.queue.enqueue import PgEnqueuer
from paperz.queue.events import PgEventPublisher

DB_NOW_SQL = text("SELECT now()")

#: Paper statuses that only make sense while one of the paper's steps is running.
IN_STEP_STATUSES: frozenset[PaperStatus] = frozenset(STEP_PAPER_STATUS.values())


async def terminal_paper_status(session: AsyncSession, paper: Paper) -> PaperStatus:
    """The status a paper gets when a run completes: ``ready`` when it has a PDF (``pdf_status``
    ``found``/``uploaded`` or a ``pdf`` artifact), else ``needs_pdf`` when ``pdf_search`` ran and
    found nothing (``pdf_status = not_found``, no ``pdf`` artifact). A run that completes without
    a PDF — e.g. a reprocess of ``analyze`` on a parked paper (U2 backfill) — must not unpark the
    paper: it stays ``needs_pdf`` in the library and the Needs PDF view."""
    if paper.pdf_status in (PdfStatus.FOUND, PdfStatus.UPLOADED):
        return PaperStatus.READY
    if paper.pdf_status == PdfStatus.NOT_FOUND:
        count = (
            await session.execute(
                select(func.count())
                .select_from(Artifact)
                .where(Artifact.paper_id == paper.id, Artifact.kind == ArtifactKind.PDF)
            )
        ).scalar_one()
        if count == 0:
            return PaperStatus.NEEDS_PDF
    return PaperStatus.READY


async def reset_paper_to_queued(
    session: AsyncSession, paper_id: UUID, publish: Callable[..., Awaitable[None]]
) -> None:
    """When an item goes back to ``queued`` (defer, retry, pause, stale reclaim), its paper
    leaves the in-step status (``resolving``, ``pdf_search``, ...) it was given when the step
    started. Terminal or parked statuses (``ready``, ``needs_pdf``, ``failed``) are kept."""
    result = await session.execute(
        update(Paper)
        .where(Paper.id == paper_id, Paper.status.in_(IN_STEP_STATUSES))
        .values(status=PaperStatus.QUEUED)
        .returning(Paper.id)
    )
    if result.first() is not None:
        await publish(PaperStatusChanged(paper_id=paper_id, status=PaperStatus.QUEUED))


def default_retry_backoff_s(attempts: int) -> float:
    """Exponential backoff after a failed attempt: 10 s, 20 s, 40 s, capped at 5 min."""
    backoff: float = min(300.0, 10.0 * 2 ** (attempts - 1))
    return backoff


class NoopStep:
    """Placeholder step (sprint 1): ``parse``/``analyze`` and, until T7 lands, all steps."""

    def __init__(self, name: StepName) -> None:
        self.name = name

    async def run(self, ctx: StepContext) -> StepResult:
        return StepResult.proceed()


class PermanentStepError(Exception):
    """A step error that retrying cannot fix (F1 live-run fix): e.g. a publisher landing page
    that refuses automated access (403) and has no confident Crossref title match.

    Unlike a plain exception, the runner fails the item **immediately** — no retry attempt is
    consumed and no backoff is scheduled — because a second attempt would get the same answer
    (design §6.7: "failed steps retry 3 times" applies to transient failures). The item and
    paper end up ``failed`` with this error as ``last_error``.
    """


class _Outcome(StrEnum):
    CONTINUE = "continue"
    PARKED = "parked"
    DONE = "done"
    STOPPED = "stopped"
    """The item left ``running`` or changed owner: stop working on it."""


class _Defer(Exception):
    """Internal control flow: the step deferred; roll back its transaction."""

    def __init__(self, result: StepResult) -> None:
        super().__init__(result.reason or "deferred")
        self.result = result


class _LostOwnership(Exception):
    """Internal control flow: the claim epoch changed mid-step; roll back and stop."""


async def _db_now(session: AsyncSession) -> datetime:
    """The database clock (same clock as the claim/recovery SQL uses for comparisons)."""
    now: datetime = (await session.execute(DB_NOW_SQL)).scalar_one()
    return now


class Pipeline:
    """An ordered set of steps plus the runner that executes them for one queue item."""

    def __init__(
        self,
        steps: Mapping[StepName, Step],
        *,
        max_attempts: int = MAX_ATTEMPTS,
        retry_backoff_s: Callable[[int], float] = default_retry_backoff_s,
    ) -> None:
        missing = [name for name in PIPELINE_ORDER if name not in steps]
        if missing:
            raise ValueError(f"pipeline is missing steps: {missing}")
        self._steps: dict[StepName, Step] = dict(steps)
        self._max_attempts = max_attempts
        self._retry_backoff_s = retry_backoff_s

    @property
    def steps(self) -> Mapping[StepName, Step]:
        return self._steps

    def step_names_for(self, item: QueueItem, paper: Paper) -> list[StepName]:
        """Steps to run for ``item`` on ``paper``, in execution order (see module docstring)."""
        start = item.start_step or DEFAULT_START_STEP[item.kind]
        begin = PIPELINE_ORDER.index(start)
        if paper.last_completed_step is not None:
            begin = max(begin, PIPELINE_ORDER.index(paper.last_completed_step) + 1)
        names = list(PIPELINE_ORDER[begin:])
        if item.steps is not None:
            subset = set(item.steps)
            names = [name for name in names if name in subset]
        return names

    @asynccontextmanager
    async def _tx(
        self, sessionmaker: async_sessionmaker[AsyncSession]
    ) -> AsyncIterator[AsyncSession]:
        """One transaction per unit of work; commits on success, rolls back on error."""
        async with sessionmaker() as session, session.begin():
            yield session

    async def _locked_item(self, session: AsyncSession, item_id: UUID) -> QueueItem:
        item = (
            await session.execute(
                select(QueueItem).where(QueueItem.id == item_id).with_for_update()
            )
        ).scalar_one_or_none()
        if item is None:
            raise LookupError(f"queue item {item_id} not found")
        return item

    async def _item(self, session: AsyncSession, item_id: UUID) -> QueueItem:
        item = (
            await session.execute(select(QueueItem).where(QueueItem.id == item_id))
        ).scalar_one_or_none()
        if item is None:
            raise LookupError(f"queue item {item_id} not found")
        return item

    async def _locked_paper(self, session: AsyncSession, paper_id: UUID) -> Paper:
        paper = (
            await session.execute(select(Paper).where(Paper.id == paper_id).with_for_update())
        ).scalar_one_or_none()
        if paper is None:
            raise LookupError(f"paper {paper_id} not found")
        return paper

    @staticmethod
    def _owns(item: QueueItem, epoch: datetime | None) -> bool:
        """Whether this runner still owns the item: running **and** same claim epoch."""
        return item.state == QueueItemState.RUNNING and item.started_at == epoch

    async def _item_state(
        self, sessionmaker: async_sessionmaker[AsyncSession], item_id: UUID
    ) -> QueueItemState:
        async with sessionmaker() as session:
            item = await self._locked_item(session, item_id)
            return item.state

    async def run_item(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        item_id: UUID,
        *,
        should_continue: Callable[[], Awaitable[bool]] | None = None,
        claim_started_at: datetime | None = None,
    ) -> QueueItemState:
        """Run the claimed (``running``) item's remaining steps, one transaction per step.

        ``claim_started_at`` is the ``started_at`` the dispatcher's claim wrote; when omitted
        (direct calls in tests) the item's current ``started_at`` is used. Every transition
        re-verifies it, so an item reclaimed and re-claimed by another process is never run
        twice: the old owner stops and rolls back.

        The remaining steps are re-read from the item (and the paper's ``last_completed_step``)
        at **every** step boundary, not once at the start: a step may extend its own item's
        ``steps`` mid-run — the parse step does exactly that after a re-parse to schedule the
        ``embed`` sub-step in the same queue item (T42) — and the extension then runs. Without
        a mid-run extension this is equivalent to computing the list once: ``last_completed_step``
        only advances past the step that just committed.

        Returns the item's state when the runner stops: ``done``, ``parked``, ``queued``
        (retry backoff, defer, or pause/stop requeue) or ``failed``. If the item was dropped,
        cancelled or reclaimed while running, no further steps run and its current state is
        returned.
        """
        async with self._tx(sessionmaker) as session:
            item = await self._locked_item(session, item_id)
            if item.state != QueueItemState.RUNNING:
                return item.state
            epoch = claim_started_at if claim_started_at is not None else item.started_at

        while True:
            async with self._tx(sessionmaker) as session:
                item = await self._locked_item(session, item_id)
                if item.state != QueueItemState.RUNNING:
                    return item.state
                paper = await self._locked_paper(session, item.paper_id)
                names = self.step_names_for(item, paper)
            if not names:
                break
            name = names[0]
            if should_continue is not None and not await should_continue():
                # Paused or shutting down: the current step already finished; requeue the item.
                return await self._requeue(sessionmaker, item_id, epoch)
            if not await self._begin_step(sessionmaker, item_id, name, epoch):
                return await self._item_state(sessionmaker, item_id)
            outcome = await self._execute_step(sessionmaker, item_id, name, epoch)
            if outcome == _Outcome.PARKED:
                return QueueItemState.PARKED
            if outcome == _Outcome.DONE:
                return QueueItemState.DONE
            if outcome == _Outcome.STOPPED:
                return await self._item_state(sessionmaker, item_id)
            # _Outcome.CONTINUE: re-read the item and run the next step.
        return await self._complete(sessionmaker, item_id, epoch)

    async def _begin_step(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        item_id: UUID,
        name: StepName,
        epoch: datetime | None,
    ) -> bool:
        """Mark the step as current (visible in the queue view) and set the paper status.

        Returns False when the item is no longer owned by this runner (not ``running``, or the
        claim epoch changed: reclaimed and re-claimed by another process).
        """
        async with self._tx(sessionmaker) as session:
            item = await self._locked_item(session, item_id)
            if not self._owns(item, epoch):
                return False
            paper = await self._locked_paper(session, item.paper_id)
            now = await _db_now(session)
            item.current_step = name
            item.heartbeat_at = now
            status = STEP_PAPER_STATUS[name]
            paper.status = status
            publisher = PgEventPublisher(session)
            await publisher(
                QueueStepChanged(
                    item_id=item.id, paper_id=paper.id, step=name.value, started_at=now
                )
            )
            await publisher(PaperStatusChanged(paper_id=paper.id, status=status))
        return True

    async def _execute_step(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        item_id: UUID,
        name: StepName,
        epoch: datetime | None,
    ) -> _Outcome:
        """Run one step in its own transaction and apply its :class:`StepResult`.

        The item row is **not** locked while ``step.run()`` executes (so the dispatcher's
        heartbeat keeps refreshing); the row is locked only for the short transition after the
        step returns, where ownership is re-verified. Losing ownership rolls the step back.
        """
        started = time.monotonic()
        try:
            async with self._tx(sessionmaker) as session:
                item = await self._item(session, item_id)
                if not self._owns(item, epoch):
                    return _Outcome.STOPPED
                paper = (
                    await session.execute(select(Paper).where(Paper.id == item.paper_id))
                ).scalar_one()
                publisher = PgEventPublisher(session)
                ctx = StepContext(
                    paper_id=paper.id,
                    queue_item_id=item.id,
                    kind=item.kind,
                    depth=item.depth,
                    exploration_run_id=item.exploration_run_id,
                    session=session,
                    enqueue=PgEnqueuer(session, publisher),
                    publish=publisher,
                )
                step = self._steps[name]
                try:
                    result = await step.run(ctx)
                except ServiceUnavailable as exc:
                    # A source, GROBID or the LLM provider being unavailable is not a
                    # failure: defer without an attempt.
                    result = StepResult.defer(exc.retry_after_s, str(exc))
                if result.outcome == "defer":
                    raise _Defer(result)
                duration_ms = max(1, int((time.monotonic() - started) * 1000))
                # Transition: lock the rows only now, and only if we still own the item.
                item = await self._locked_item(session, item_id)
                if not self._owns(item, epoch):
                    raise _LostOwnership
                paper = await self._locked_paper(session, item.paper_id)
                now = await _db_now(session)
                paper.last_completed_step = name
                session.add(
                    StepTiming(
                        queue_item_id=item.id,
                        paper_id=paper.id,
                        step=name,
                        duration_ms=duration_ms,
                    )
                )
                if result.outcome == "continue":
                    return _Outcome.CONTINUE
                # park / done: the step completed; commit its changes and close the item.
                item.state = (
                    QueueItemState.PARKED if result.outcome == "park" else QueueItemState.DONE
                )
                item.finished_at = now
                item.current_step = None
                item.started_at = None
                item.heartbeat_at = None
                item.last_error = None
                if result.outcome == "done":
                    status = await terminal_paper_status(session, paper)
                    paper.status = status
                    await publisher(PaperStatusChanged(paper_id=paper.id, status=status))
                await publisher(
                    QueueItemChanged(
                        item_id=item.id,
                        paper_id=paper.id,
                        state=item.state,
                        priority=item.priority,
                    )
                )
                return _Outcome.PARKED if result.outcome == "park" else _Outcome.DONE
        except _Defer as defer:
            await self._record_defer(sessionmaker, item_id, epoch, defer.result)
            return _Outcome.STOPPED
        except _LostOwnership:
            return _Outcome.STOPPED
        except PermanentStepError as exc:
            await self._record_permanent_failure(sessionmaker, item_id, epoch, exc)
            return _Outcome.STOPPED
        except Exception as exc:
            await self._record_failure(sessionmaker, item_id, epoch, exc)
            return _Outcome.STOPPED

    async def _record_defer(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        item_id: UUID,
        epoch: datetime | None,
        result: StepResult,
    ) -> None:
        """Back to ``queued`` with ``not_before``, without consuming an attempt."""
        # Clamp to >= 1 s so a zero/negative retry_after cannot make the dispatcher spin.
        delay_s = max(1.0, result.delay_s if result.delay_s is not None else 60.0)
        async with self._tx(sessionmaker) as session:
            item = await self._locked_item(session, item_id)
            if not self._owns(item, epoch):
                return  # reclaimed by another process: it owns the item now
            now = await _db_now(session)
            item.state = QueueItemState.QUEUED
            item.not_before = now + timedelta(seconds=delay_s)
            item.current_step = None
            item.started_at = None
            item.heartbeat_at = None
            item.last_error = result.reason
            publisher = PgEventPublisher(session)
            await reset_paper_to_queued(session, item.paper_id, publisher)
            await publisher(
                QueueItemChanged(
                    item_id=item.id,
                    paper_id=item.paper_id,
                    state=item.state,
                    priority=item.priority,
                    error=item.last_error,
                )
            )

    async def _record_permanent_failure(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        item_id: UUID,
        epoch: datetime | None,
        exc: PermanentStepError,
    ) -> None:
        """Fail the item immediately on a :class:`PermanentStepError`: no attempt consumed, no
        backoff scheduled — retrying cannot change the answer (e.g. a 403 bot wall)."""
        async with self._tx(sessionmaker) as session:
            item = await self._locked_item(session, item_id)
            if not self._owns(item, epoch):
                return  # reclaimed by another process: it owns the item now
            paper = await self._locked_paper(session, item.paper_id)
            now = await _db_now(session)
            item.state = QueueItemState.FAILED
            item.finished_at = now
            item.not_before = None
            item.current_step = None
            item.started_at = None
            item.heartbeat_at = None
            item.last_error = f"{type(exc).__name__}: {exc}"[:4000]
            paper.status = PaperStatus.FAILED
            publisher = PgEventPublisher(session)
            await publisher(PaperStatusChanged(paper_id=paper.id, status=PaperStatus.FAILED))
            await publisher(
                QueueItemChanged(
                    item_id=item.id,
                    paper_id=item.paper_id,
                    state=item.state,
                    priority=item.priority,
                    error=item.last_error,
                )
            )

    async def _record_failure(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        item_id: UUID,
        epoch: datetime | None,
        exc: Exception,
    ) -> None:
        """Count the attempt; requeue with backoff, or fail the item at ``max_attempts``."""
        async with self._tx(sessionmaker) as session:
            item = await self._locked_item(session, item_id)
            if not self._owns(item, epoch):
                return  # reclaimed by another process: it owns the item now
            paper = await self._locked_paper(session, item.paper_id)
            now = await _db_now(session)
            item.attempts += 1
            item.current_step = None
            item.started_at = None
            item.heartbeat_at = None
            item.last_error = f"{type(exc).__name__}: {exc}"[:4000]
            publisher = PgEventPublisher(session)
            if item.attempts >= self._max_attempts:
                item.state = QueueItemState.FAILED
                item.finished_at = now
                item.not_before = None
                paper.status = PaperStatus.FAILED
                await publisher(PaperStatusChanged(paper_id=paper.id, status=PaperStatus.FAILED))
            else:
                item.state = QueueItemState.QUEUED
                item.not_before = now + timedelta(seconds=self._retry_backoff_s(item.attempts))
                if paper.status in IN_STEP_STATUSES:
                    paper.status = PaperStatus.QUEUED
                    await publisher(
                        PaperStatusChanged(paper_id=paper.id, status=PaperStatus.QUEUED)
                    )
            await publisher(
                QueueItemChanged(
                    item_id=item.id,
                    paper_id=paper.id,
                    state=item.state,
                    priority=item.priority,
                    error=item.last_error,
                )
            )

    async def _requeue(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        item_id: UUID,
        epoch: datetime | None,
    ) -> QueueItemState:
        """Pause/stop: the item finished its current step and goes back to ``queued``."""
        async with self._tx(sessionmaker) as session:
            item = await self._locked_item(session, item_id)
            if not self._owns(item, epoch):
                return item.state
            item.state = QueueItemState.QUEUED
            item.current_step = None
            item.started_at = None
            item.heartbeat_at = None
            item.not_before = None
            publisher = PgEventPublisher(session)
            await reset_paper_to_queued(session, item.paper_id, publisher)
            await publisher(
                QueueItemChanged(
                    item_id=item.id,
                    paper_id=item.paper_id,
                    state=item.state,
                    priority=item.priority,
                )
            )
            return QueueItemState.QUEUED

    async def _complete(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        item_id: UUID,
        epoch: datetime | None,
    ) -> QueueItemState:
        """All steps ran: the item is ``done`` and the paper gets its terminal status
        (:func:`terminal_paper_status` — ``ready``, or ``needs_pdf`` for a paper the run left
        without a PDF, so a reprocess of ``analyze`` on a parked paper does not unpark it)."""
        async with self._tx(sessionmaker) as session:
            item = await self._locked_item(session, item_id)
            if not self._owns(item, epoch):
                return item.state
            paper = await self._locked_paper(session, item.paper_id)
            now = await _db_now(session)
            item.state = QueueItemState.DONE
            item.finished_at = now
            item.current_step = None
            item.started_at = None
            item.heartbeat_at = None
            item.last_error = None
            status = await terminal_paper_status(session, paper)
            paper.status = status
            publisher = PgEventPublisher(session)
            await publisher(PaperStatusChanged(paper_id=paper.id, status=status))
            await publisher(
                QueueItemChanged(
                    item_id=item.id,
                    paper_id=paper.id,
                    state=item.state,
                    priority=item.priority,
                )
            )
            return QueueItemState.DONE
