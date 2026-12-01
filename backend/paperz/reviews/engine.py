"""The review page build engine (design §6.8, §9.5; planning/2026-11-30-sprint-3.md T34).

The engine runs in the worker's ``maintenance`` lane (see :mod:`paperz.reviews.jobs` and
:mod:`paperz.worker`):

- :meth:`ReviewEngine.maybe_start_nightly` is the periodic tick: it re-reads
  ``settings['reviews.schedule']`` (so a change applies without a restart), and when the local
  time in the schedule's timezone is at/after the configured hour and no nightly run started on
  that local date yet, it starts one — the once-per-day guard is a Postgres **advisory lock** plus
  the ``review_build_runs`` rows, so two workers never both start the nightly run;
- :meth:`ReviewEngine.run_nightly` builds the pending labels **one at a time** (the LLM client —
  and so the provider throttle — is shared with the paper queue), each with an incremental
  update, unless the label needs a full rebuild (merge flag, paper count doubled since the last
  full build, or more than :data:`~paperz.contracts.labels.REVIEW_CLUSTER_MAX_PAPERS` new papers);
- :meth:`ReviewEngine.run_manual_run` runs one "rebuild now" job deferred by the API.

A build of one label is three phases (kept separate so tests can interleave a human save between
them — the human-edit race):

1. :meth:`ReviewEngine.plan_build` — read the label, its page, the pending papers, the typed
   citation edges and the clusters, and record the page *fingerprint* (``updated_at`` + latest
   revision id);
2. :meth:`ReviewEngine.run_llm` — the LLM calls (``review_update``, or ``review_notes`` per
   cluster + ``review_rebuild``), every call with ``label_id`` set so the ``llm_usage`` rows are
   attributed; after every result, unknown ``[@key]`` citations are stripped and logged;
3. :meth:`ReviewEngine.apply_build` — re-check the fingerprint under the page row's ``FOR UPDATE``
   lock: if a human saved the page after the plan was made, the LLM result is **discarded** (no
   revision, state ``skipped``, the label stays pending); otherwise the save writes the page and a
   revision, advances ``built_through`` (only on a successful LLM save) and publishes
   ``ReviewPageUpdated`` / ``ReviewBuildChanged``.

Run bookkeeping: one ``review_build_runs`` row per run (nightly or manual) with the labels built /
failed, the total cost of the calls and the run-level error. ``LlmUnavailable`` mid-run stops the
run and leaves the remaining labels pending; a permanent ``LlmError`` on one label marks that
label failed and the run continues with the next.

A full rebuild always runs the map/reduce pair — one ``review_notes`` call per cluster, then one
``review_rebuild`` composing the page from the notes (even for a single cluster: the estimate's
``1 + ceil(papers / 20)`` calls matches, and the composition step keeps human text continuity via
the current page in the ``review_rebuild`` input).
"""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import LlmTask
from paperz.contracts.errors import ServiceUnavailable
from paperz.contracts.events import ReviewBuildChanged, ReviewPageUpdated
from paperz.contracts.labels import (
    REVIEW_CLUSTER_MAX_PAPERS,
    ReviewAuthor,
    ReviewBuildMode,
    ReviewBuildState,
    ReviewTrigger,
)
from paperz.contracts.llm import DEFAULT_LLM_MODEL, LlmClient, LlmMessage, PromptRepo
from paperz.contracts.pipeline import EventPublisher
from paperz.llm.defaults.reviews import (
    ClusterNotes,
    ReviewEdgeView,
    ReviewNotesInput,
    ReviewPaperView,
    ReviewRebuildInput,
    ReviewUpdateInput,
    load_and_render_review_notes,
    load_and_render_review_rebuild,
    load_and_render_review_update,
)
from paperz.models.labels import Label
from paperz.models.reviews import ReviewBuildRun, ReviewPage
from paperz.queue.events import publish as pg_publish
from paperz.reviews.citations import extract_citation_keys, strip_unknown_citations
from paperz.reviews.cluster import ClusterPaper, cluster_papers
from paperz.reviews.queries import (
    LabelledPaper,
    edge_views,
    effective_primary_type_keys,
    get_label,
    get_page,
    is_review_eligible,
    label_edges,
    label_paper_rows,
    latest_summaries,
    library_citation_keys,
    nightly_run_started_on,
    pending_labels,
    review_paper_view,
)
from paperz.reviews.schedule import get_review_schedule, is_due, local_date
from paperz.reviews.store import (
    fingerprint_matches,
    lock_page,
    page_fingerprint,
    revision_count,
    write_save,
)
from paperz.schemas.llm_outputs_labels import (
    ReviewNotesOutput,
    ReviewRebuildOutput,
    ReviewUpdateOutput,
)
from paperz.schemas.reviews import ReviewRebuildResponse

__all__ = [
    "CHARACTERS_PER_TOKEN",
    "OUTPUT_BUDGET_TOKENS",
    "LabelBuildPlan",
    "LabelBuildResult",
    "LlmOutputs",
    "ReviewEngine",
    "estimate_rebuild",
    "resolve_build_mode",
    "utcnow",
]

logger = logging.getLogger("paperz.reviews.engine")

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    return datetime.now(UTC)


#: The estimate prices the rendered prompts at ``characters / 4`` input tokens plus a fixed
#: output budget per call (the prompts are rendered for real, so their size is known).
CHARACTERS_PER_TOKEN = 4

#: Output token budget per review task for cost estimates (the page is a few thousand tokens;
#: cluster notes less).
OUTPUT_BUDGET_TOKENS: dict[LlmTask, int] = {
    LlmTask.REVIEW_UPDATE: 4096,
    LlmTask.REVIEW_NOTES: 2048,
    LlmTask.REVIEW_REBUILD: 4096,
}

#: Advisory-lock key prefix for the once-per-day nightly guard (one lock per local date).
NIGHTLY_LOCK_KEY = "paperz-review-nightly"

NIGHTLY_LOCK_SQL = text("SELECT pg_advisory_xact_lock(hashtext(:key)::bigint)")


@dataclass(frozen=True)
class LabelBuildPlan:
    """Everything one label build needs, read in the plan phase (see the module docstring)."""

    label: Label
    trigger: ReviewTrigger
    """The run-level trigger (``nightly`` / ``manual``); the revision trigger may be
    ``auto_full`` when the doubling rule fired."""
    mode: ReviewBuildMode
    revision_trigger: ReviewTrigger
    page: ReviewPage | None
    fingerprint: tuple[datetime | None, int]
    current_content_md: str
    built_through: datetime | None
    needs_full_rebuild: bool
    papers_at_full_build: int | None
    all_rows: tuple[LabelledPaper, ...]
    """One row per paper of the label (deduplicated), effective (non-rejected)."""
    pending_rows: tuple[LabelledPaper, ...]
    views: dict[UUID, ReviewPaperView]
    """The prompt view per includable paper id (eligible and with a citation key)."""
    keys_by_paper: dict[UUID, str]
    edges: tuple[ReviewEdgeView, ...]
    """All in-label typed edges (key-based)."""
    clusters: tuple[tuple[UUID, ...], ...]
    """Full rebuild: clusters of paper ids (at most ``REVIEW_CLUSTER_MAX_PAPERS`` each)."""
    new_paper_ids: tuple[UUID, ...]
    """Pending papers that go into the incremental prompt (eligible + citation key)."""
    citation_keys: tuple[str, ...]
    library_keys: frozenset[str]
    keyless_paper_ids: tuple[UUID, ...]
    paper_count: int
    """Eligible papers of the label (the count the doubling rule compares)."""

    @property
    def new_papers(self) -> tuple[ReviewPaperView, ...]:
        return tuple(self.views[pid] for pid in self.new_paper_ids)


@dataclass
class LlmOutputs:
    """The cleaned LLM results of one label build."""

    content_md: str
    change_summary: str
    model: str
    cost_usd: float
    calls: int
    notes: tuple[ClusterNotes, ...] = ()


@dataclass
class LabelBuildResult:
    """The outcome of building one label within a run."""

    label_id: UUID
    state: ReviewBuildState
    mode: ReviewBuildMode
    cost_usd: float = 0.0
    error: str | None = None
    revision_id: UUID | None = None


def resolve_build_mode(
    *,
    requested: ReviewBuildMode,
    needs_full_rebuild: bool,
    pending_count: int,
    paper_count: int,
    papers_at_full_build: int | None,
) -> tuple[ReviewBuildMode, bool]:
    """The effective build mode and whether the automatic full-rebuild (doubling) rule fired.

    Full when: the merge flag is set; the label's paper count is at least twice
    ``papers_at_full_build`` and at least 4 (the auto-full rule, design §6.8); or an incremental
    build would have more than :data:`REVIEW_CLUSTER_MAX_PAPERS` new papers.
    """
    if needs_full_rebuild:
        return ReviewBuildMode.FULL, False
    if (
        papers_at_full_build is not None
        and paper_count >= 4
        and paper_count >= 2 * papers_at_full_build
    ):
        return ReviewBuildMode.FULL, True
    if requested == ReviewBuildMode.INCREMENTAL and pending_count > REVIEW_CLUSTER_MAX_PAPERS:
        return ReviewBuildMode.FULL, False
    return requested, False


async def _plan(
    session: AsyncSession,
    label_id: UUID,
    *,
    trigger: ReviewTrigger,
    requested_mode: ReviewBuildMode,
) -> LabelBuildPlan | None:
    """Read everything a build of ``label_id`` needs (the plan phase). ``None`` when the label
    does not exist or is merged away."""
    label = await get_label(session, label_id)
    if label is None or label.merged_into is not None:
        return None
    page = await get_page(session, label_id)
    fingerprint = await page_fingerprint(session, label_id)
    built_through = page.built_through if page is not None else None

    # One row per paper: a paper can carry both an llm and a human row for the same label; the
    # watermark is the newest of them.
    rows_by_paper: dict[UUID, LabelledPaper] = {}
    for row in await label_paper_rows(session, label_id):
        existing = rows_by_paper.get(row.paper.id)
        if existing is None or row.labelled_at > existing.labelled_at:
            rows_by_paper[row.paper.id] = row
    rows = tuple(rows_by_paper.values())

    paper_ids = list(rows_by_paper)
    summaries = await latest_summaries(session, paper_ids)
    type_keys = await effective_primary_type_keys(session, paper_ids)
    library_keys = frozenset(await library_citation_keys(session))
    raw_edges = await label_edges(session, paper_ids)

    views: dict[UUID, ReviewPaperView] = {}
    keyless: list[UUID] = []
    eligible_count = 0
    for row in rows:
        if not is_review_eligible(row.paper, row.paper.id in summaries):
            continue
        eligible_count += 1
        if not row.paper.citation_key:
            keyless.append(row.paper.id)
            continue
        views[row.paper.id] = review_paper_view(
            row, summaries.get(row.paper.id), type_keys.get(row.paper.id)
        )
    keys_by_paper = {pid: view.citation_key for pid, view in views.items()}
    edges = tuple(edge_views(list(raw_edges), keys_by_paper))

    pending_rows = tuple(
        sorted(
            (r for r in rows if built_through is None or r.labelled_at > built_through),
            key=lambda r: (r.labelled_at, r.paper.id),
        )
    )
    new_paper_ids = tuple(r.paper.id for r in pending_rows if r.paper.id in views)

    mode, auto_full = resolve_build_mode(
        requested=requested_mode,
        needs_full_rebuild=page.needs_full_rebuild if page is not None else False,
        pending_count=len(new_paper_ids),
        paper_count=eligible_count,
        papers_at_full_build=page.papers_at_full_build if page is not None else None,
    )
    revision_trigger = ReviewTrigger.AUTO_FULL if auto_full else trigger

    clusters: tuple[tuple[UUID, ...], ...] = ()
    if mode == ReviewBuildMode.FULL and views:
        papers_by_id = {r.paper.id: r.paper for r in rows}
        cluster_input = [
            ClusterPaper(
                paper_id=pid,
                citation_key=keys_by_paper[pid],
                embedding=papers_by_id[pid].embedding,
            )
            for pid in views
        ]
        clusters = tuple(
            tuple(p.paper_id for p in cluster)
            for cluster in cluster_papers(
                cluster_input, [(citing, cited) for citing, cited, _ in raw_edges]
            )
        )

    current_content_md = page.content_md if page is not None else ""
    citation_keys = tuple(
        sorted(
            set(keys_by_paper.values())
            | {k for k in extract_citation_keys(current_content_md) if k in library_keys}
        )
    )
    return LabelBuildPlan(
        label=label,
        trigger=trigger,
        mode=mode,
        revision_trigger=revision_trigger,
        page=page,
        fingerprint=fingerprint,
        current_content_md=current_content_md,
        built_through=built_through,
        needs_full_rebuild=page.needs_full_rebuild if page is not None else False,
        papers_at_full_build=page.papers_at_full_build if page is not None else None,
        all_rows=rows,
        pending_rows=pending_rows,
        views=views,
        keys_by_paper=keys_by_paper,
        edges=edges,
        clusters=clusters,
        new_paper_ids=new_paper_ids,
        citation_keys=citation_keys,
        library_keys=library_keys,
        keyless_paper_ids=tuple(keyless),
        paper_count=eligible_count,
    )


class ReviewEngine:
    """The review build engine (see the module docstring). Collaborators are injected; the
    engine runs its own short transactions through ``sessionmaker`` (never a request session),
    exactly like the LLM client's Postgres repos."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        *,
        llm: LlmClient,
        prompts: PromptRepo,
        clock: Clock = utcnow,
        publish: EventPublisher | None = None,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._llm = llm
        self._prompts = prompts
        self._clock = clock
        self._publish = publish

    async def _emit(
        self, session: AsyncSession, event: ReviewBuildChanged | ReviewPageUpdated
    ) -> None:
        if self._publish is not None:
            await self._publish(event)
        else:
            await pg_publish(session, event)

    # ------------------------------------------------------------------ scheduling

    async def maybe_start_nightly(self) -> UUID | None:
        """The periodic tick: start the nightly run when it is due (and not started yet on this
        local date). Returns the run id, or ``None`` when nothing was started."""
        now = self._clock()
        async with self._sessionmaker.begin() as session:
            schedule = await get_review_schedule(session)
        if not is_due(schedule, now):
            return None
        day = local_date(schedule, now)
        async with self._sessionmaker.begin() as session:
            # Serialize the guard across workers: the lock is held until this short transaction
            # commits, and the run row inserted below is what the next worker sees.
            await session.execute(
                NIGHTLY_LOCK_SQL, {"key": f"{NIGHTLY_LOCK_KEY}:{day.isoformat()}"}
            )
            if await nightly_run_started_on(session, schedule.timezone, day):
                return None
            run = ReviewBuildRun(trigger=ReviewTrigger.NIGHTLY, started_at=now)
            session.add(run)
            await session.flush()
            run_id = run.id
            await self._emit(
                session,
                ReviewBuildChanged(run_id=run_id, label_id=None, state=ReviewBuildState.RUNNING),
            )
        await self.run_nightly(run_id)
        return run_id

    # ------------------------------------------------------------------ runs

    async def _get_or_insert_run(
        self, session: AsyncSession, run_id: UUID, *, trigger: ReviewTrigger
    ) -> ReviewBuildRun:
        """Fetch the run row, inserting a fresh one when it does not exist yet.

        The insert uses ``ON CONFLICT (id) DO NOTHING`` + re-select: the API defers the
        ``review-build`` job before/without its run-row transaction being visible yet, so the
        worker can end up inserting while the API's row is still uncommitted — that must wait for
        the API transaction and then reuse its row, not raise a unique violation.
        """
        stmt = pg_insert(ReviewBuildRun).values(
            id=run_id, trigger=trigger, started_at=self._clock()
        )
        await session.execute(stmt.on_conflict_do_nothing(index_elements=["id"]))
        run = (
            await session.execute(select(ReviewBuildRun).where(ReviewBuildRun.id == run_id))
        ).scalar_one()
        assert run is not None
        return run

    async def run_nightly(self, run_id: UUID) -> None:
        """Build every pending label, one at a time. ``LlmUnavailable`` stops the run (the
        remaining labels stay pending, the error is recorded on the run row). Any other
        unexpected failure also finishes the run row with the error, so the once-per-day guard
        never swallows a crashed run silently."""
        async with self._sessionmaker.begin() as session:
            label_ids = [label.id for label in await pending_labels(session)]
        built = failed = 0
        cost = 0.0
        error: str | None = None
        try:
            for label_id in label_ids:
                sink: list[float] = []  # cost of the LLM calls made for this label
                try:
                    result = await self.build_label(
                        run_id,
                        label_id,
                        trigger=ReviewTrigger.NIGHTLY,
                        requested_mode=ReviewBuildMode.INCREMENTAL,
                        cost_sink=sink,
                    )
                except ServiceUnavailable as exc:  # LlmUnavailable & co: stop the run, defer
                    error = f"{type(exc).__name__}: {exc}"
                    cost += sum(sink)
                    logger.warning("review run %s stopped: %s", run_id, error)
                    break
                cost += result.cost_usd
                if result.state == ReviewBuildState.DONE:
                    built += 1
                elif result.state == ReviewBuildState.FAILED:
                    failed += 1
        except Exception as exc:  # never leave the run row unfinished
            logger.exception("review run %s crashed", run_id)
            error = f"{type(exc).__name__}: {exc}"
        await self._finish_run(run_id, built=built, failed=failed, cost=cost, error=error)

    async def run_manual_run(self, run_id: UUID, label_id: UUID, mode: ReviewBuildMode) -> None:
        """One manual "rebuild now" job: build the label (the run row was created by the API
        route; re-created defensively here — race-free — if that transaction is not visible
        yet)."""
        async with self._sessionmaker.begin() as session:
            await self._get_or_insert_run(session, run_id, trigger=ReviewTrigger.MANUAL)
            await self._emit(
                session,
                ReviewBuildChanged(run_id=run_id, label_id=None, state=ReviewBuildState.RUNNING),
            )
        sink: list[float] = []
        error: str | None = None
        result: LabelBuildResult | None = None
        try:
            result = await self.build_label(
                run_id, label_id, trigger=ReviewTrigger.MANUAL, requested_mode=mode, cost_sink=sink
            )
        except ServiceUnavailable as exc:
            error = f"{type(exc).__name__}: {exc}"
        except Exception as exc:  # never leave the run row unfinished
            logger.exception("manual review run %s crashed", run_id)
            error = f"{type(exc).__name__}: {exc}"
        cost = (result.cost_usd if result is not None else 0.0) + sum(sink)
        await self._finish_run(
            run_id,
            built=1 if result is not None and result.state == ReviewBuildState.DONE else 0,
            failed=1 if result is not None and result.state == ReviewBuildState.FAILED else 0,
            cost=cost,
            error=error if error is not None else (result.error if result is not None else None),
        )

    async def _finish_run(
        self, run_id: UUID, *, built: int, failed: int, cost: float, error: str | None
    ) -> None:
        async with self._sessionmaker.begin() as session:
            run = await self._get_or_insert_run(session, run_id, trigger=ReviewTrigger.NIGHTLY)
            run.labels_built = built
            run.labels_failed = failed
            run.cost_usd = Decimal(str(round(cost, 6)))
            run.error = error
            run.finished_at = self._clock()
            await session.flush()
            await self._emit(
                session,
                ReviewBuildChanged(
                    run_id=run_id,
                    label_id=None,
                    state=ReviewBuildState.DONE if error is None else ReviewBuildState.FAILED,
                ),
            )

    # ------------------------------------------------------------------ one label

    async def plan_build(
        self, label_id: UUID, *, trigger: ReviewTrigger, requested_mode: ReviewBuildMode
    ) -> LabelBuildPlan | None:
        """The plan phase of one label build (phase 1 of 3)."""
        async with self._sessionmaker.begin() as session:
            return await _plan(session, label_id, trigger=trigger, requested_mode=requested_mode)

    async def build_label(
        self,
        run_id: UUID,
        label_id: UUID,
        *,
        trigger: ReviewTrigger,
        requested_mode: ReviewBuildMode,
        cost_sink: list[float] | None = None,
    ) -> LabelBuildResult:
        """Build one label: plan → LLM calls → apply (see the module docstring). A permanent
        ``LlmError`` marks the label failed (its already-made calls' cost still counts, via
        ``cost_sink``); ``LlmUnavailable`` propagates to the run."""
        plan = await self.plan_build(label_id, trigger=trigger, requested_mode=requested_mode)
        if plan is None:
            async with self._sessionmaker.begin() as session:
                await self._emit(
                    session,
                    ReviewBuildChanged(
                        run_id=run_id, label_id=label_id, state=ReviewBuildState.SKIPPED
                    ),
                )
            return LabelBuildResult(
                label_id=label_id,
                state=ReviewBuildState.SKIPPED,
                mode=requested_mode,
                error="label not found or merged",
            )
        for paper_id in plan.keyless_paper_ids:
            logger.warning(
                "paper %s has no citation_key; excluded from the review prompt of label %s (%s)",
                paper_id,
                plan.label.id,
                plan.label.name,
            )
        try:
            outputs = await self.run_llm(plan, cost_sink=cost_sink)
        except ServiceUnavailable:
            raise
        except Exception as exc:  # permanent LlmError on this label: fail it, run continues
            logger.exception("review build of label %s failed permanently", label_id)
            async with self._sessionmaker.begin() as session:
                await self._emit(
                    session,
                    ReviewBuildChanged(
                        run_id=run_id, label_id=label_id, state=ReviewBuildState.FAILED
                    ),
                )
            return LabelBuildResult(
                label_id=label_id,
                state=ReviewBuildState.FAILED,
                mode=plan.mode,
                cost_usd=sum(cost_sink or []),
                error=str(exc),
            )
        if outputs is None:
            async with self._sessionmaker.begin() as session:
                await self._emit(
                    session,
                    ReviewBuildChanged(
                        run_id=run_id, label_id=label_id, state=ReviewBuildState.SKIPPED
                    ),
                )
            return LabelBuildResult(
                label_id=label_id, state=ReviewBuildState.SKIPPED, mode=plan.mode
            )
        return await self.apply_build(run_id, plan, outputs)

    async def run_llm(
        self, plan: LabelBuildPlan, *, cost_sink: list[float] | None = None
    ) -> LlmOutputs | None:
        """The LLM calls of one build (``None`` when there is nothing to send). Every call sets
        ``label_id``; after every result, unknown citation keys are stripped and logged. The cost
        of every call made is appended to ``cost_sink`` (when given), so a run that fails midway
        still accounts for the calls it already made."""
        if plan.mode == ReviewBuildMode.INCREMENTAL:
            if not plan.new_paper_ids:
                return None
            update_inp = ReviewUpdateInput(
                label_name=plan.label.name,
                label_description=plan.label.description or "",
                current_content_md=plan.current_content_md,
                new_papers=plan.new_papers,
                edges=plan.edges,
                citation_keys=plan.citation_keys,
            )
            messages, prompt_version = await load_and_render_review_update(
                self._prompts, update_inp
            )
            update_result = await self._llm.complete_structured(
                task=LlmTask.REVIEW_UPDATE,
                messages=messages,
                output_model=ReviewUpdateOutput,
                prompt_version=prompt_version,
                label_id=plan.label.id,
            )
            content = self._strip(plan, update_result.output.content_md, task=LlmTask.REVIEW_UPDATE)
            logger.info(
                "review_update label=%s (%s): %s",
                plan.label.id,
                plan.label.name,
                update_result.output.change_summary,
            )
            if cost_sink is not None:
                cost_sink.append(update_result.usage.cost_usd or 0.0)
            return LlmOutputs(
                content_md=content,
                change_summary=update_result.output.change_summary,
                model=update_result.usage.model,
                cost_usd=update_result.usage.cost_usd or 0.0,
                calls=1,
            )
        # Full rebuild: one review_notes call per cluster, then review_rebuild.
        notes: list[ClusterNotes] = []
        cost = 0.0
        calls = 0
        for index, cluster_ids in enumerate(plan.clusters):
            cluster_keys = {plan.keys_by_paper[pid] for pid in cluster_ids}
            papers = tuple(plan.views[pid] for pid in cluster_ids)
            edges = tuple(
                edge
                for edge in plan.edges
                if edge.citing_key in cluster_keys and edge.cited_key in cluster_keys
            )
            notes_inp = ReviewNotesInput(
                label_name=plan.label.name,
                label_description=plan.label.description or "",
                papers=papers,
                edges=edges,
                citation_keys=tuple(sorted(cluster_keys)),
            )
            messages, prompt_version = await load_and_render_review_notes(self._prompts, notes_inp)
            notes_result = await self._llm.complete_structured(
                task=LlmTask.REVIEW_NOTES,
                messages=messages,
                output_model=ReviewNotesOutput,
                prompt_version=prompt_version,
                label_id=plan.label.id,
            )
            notes_md = self._strip(plan, notes_result.output.notes_md, task=LlmTask.REVIEW_NOTES)
            heading = (
                notes_result.output.themes[0]
                if notes_result.output.themes
                else f"Cluster {index + 1}"
            )
            notes.append(
                ClusterNotes(
                    heading=heading, notes_md=notes_md, themes=tuple(notes_result.output.themes)
                )
            )
            call_cost = notes_result.usage.cost_usd or 0.0
            cost += call_cost
            if cost_sink is not None:
                cost_sink.append(call_cost)
            calls += 1
        if not notes:
            return None
        rebuild_inp = ReviewRebuildInput(
            label_name=plan.label.name,
            label_description=plan.label.description or "",
            cluster_notes=tuple(notes),
            current_content_md=plan.current_content_md,
            citation_keys=plan.citation_keys,
        )
        messages, prompt_version = await load_and_render_review_rebuild(self._prompts, rebuild_inp)
        rebuild_result = await self._llm.complete_structured(
            task=LlmTask.REVIEW_REBUILD,
            messages=messages,
            output_model=ReviewRebuildOutput,
            prompt_version=prompt_version,
            label_id=plan.label.id,
        )
        content = self._strip(plan, rebuild_result.output.content_md, task=LlmTask.REVIEW_REBUILD)
        logger.info(
            "review_rebuild label=%s (%s): %s",
            plan.label.id,
            plan.label.name,
            rebuild_result.output.change_summary,
        )
        if cost_sink is not None:
            cost_sink.append(rebuild_result.usage.cost_usd or 0.0)
        return LlmOutputs(
            content_md=content,
            change_summary=rebuild_result.output.change_summary,
            model=rebuild_result.usage.model,
            cost_usd=cost + (rebuild_result.usage.cost_usd or 0.0),
            calls=calls + 1,
            notes=tuple(notes),
        )

    def _strip(self, plan: LabelBuildPlan, content_md: str, *, task: LlmTask) -> str:
        cleaned, count, keys = strip_unknown_citations(content_md, set(plan.library_keys))
        if count:
            logger.warning(
                "%s for label %s (%s): stripped %d unknown citation key(s) %s",
                task.value,
                plan.label.id,
                plan.label.name,
                count,
                keys,
            )
        return cleaned

    async def apply_build(
        self, run_id: UUID, plan: LabelBuildPlan, outputs: LlmOutputs
    ) -> LabelBuildResult:
        """Save the LLM result — unless a human saved the page after the plan was made (the
        human-edit race: the fingerprint is re-checked under the page row's lock)."""
        now = self._clock()
        async with self._sessionmaker.begin() as session:
            page = await lock_page(session, plan.label.id, now)
            fingerprint = (page.updated_at, await revision_count(session, plan.label.id))
            if not fingerprint_matches(plan.fingerprint, fingerprint):
                logger.info(
                    "review build of label %s discarded: the page was saved by a human meanwhile",
                    plan.label.id,
                )
                await self._emit(
                    session,
                    ReviewBuildChanged(
                        run_id=run_id, label_id=plan.label.id, state=ReviewBuildState.SKIPPED
                    ),
                )
                return LabelBuildResult(
                    label_id=plan.label.id, state=ReviewBuildState.SKIPPED, mode=plan.mode
                )
            page, revision = await write_save(
                session,
                label_id=plan.label.id,
                content_md=outputs.content_md,
                author=ReviewAuthor.LLM,
                user_id=None,
                trigger=plan.revision_trigger,
                model=outputs.model,
                now=now,
                page=page,
            )
            page.last_built_at = now
            scope = plan.pending_rows if plan.mode == ReviewBuildMode.INCREMENTAL else plan.all_rows
            if scope:
                page.built_through = max(r.labelled_at for r in scope)
            if plan.mode == ReviewBuildMode.FULL:
                page.last_full_build_at = now
                page.papers_at_full_build = plan.paper_count
            page.needs_full_rebuild = False
            await session.flush()
            await self._emit(
                session,
                ReviewBuildChanged(
                    run_id=run_id, label_id=plan.label.id, state=ReviewBuildState.DONE
                ),
            )
            await self._emit(
                session,
                ReviewPageUpdated(
                    label_id=plan.label.id, revision_id=revision.id, author=ReviewAuthor.LLM
                ),
            )
            return LabelBuildResult(
                label_id=plan.label.id,
                state=ReviewBuildState.DONE,
                mode=plan.mode,
                cost_usd=outputs.cost_usd,
                revision_id=revision.id,
            )


# --------------------------------------------------------------------------- estimates


async def estimate_rebuild(
    session: AsyncSession,
    prompts: PromptRepo,
    label_id: UUID,
    requested_mode: ReviewBuildMode,
    *,
    models: Mapping[LlmTask, str],
    prices: Mapping[str, Mapping[str, float]],
) -> ReviewRebuildResponse | None:
    """The "rebuild now" cost estimate: the build is planned and its prompts are **rendered for
    real**, then priced at ``characters / 4`` input tokens plus the per-task output budget with
    the configured model (through :func:`paperz.llm.cost.cost_usd` and the ``llm.prices``
    overrides). ``None`` when the label does not exist or is merged."""
    from paperz.llm.cost import cost_usd  # lazy: keeps litellm out of the API import chain
    from paperz.llm.settings import ModelPrice

    plan = await _plan(
        session, label_id, trigger=ReviewTrigger.MANUAL, requested_mode=requested_mode
    )
    if plan is None:
        return None
    calls: list[tuple[LlmTask, list[LlmMessage]]] = []
    if plan.mode == ReviewBuildMode.INCREMENTAL:
        if plan.new_paper_ids:
            update_inp = ReviewUpdateInput(
                label_name=plan.label.name,
                label_description=plan.label.description or "",
                current_content_md=plan.current_content_md,
                new_papers=plan.new_papers,
                edges=plan.edges,
                citation_keys=plan.citation_keys,
            )
            messages, _ = await load_and_render_review_update(prompts, update_inp)
            calls.append((LlmTask.REVIEW_UPDATE, list(messages)))
    else:
        for cluster_ids in plan.clusters:
            cluster_keys = {plan.keys_by_paper[pid] for pid in cluster_ids}
            cluster_papers = tuple(plan.views[pid] for pid in cluster_ids)
            cluster_edges = tuple(
                edge
                for edge in plan.edges
                if edge.citing_key in cluster_keys and edge.cited_key in cluster_keys
            )
            notes_inp = ReviewNotesInput(
                label_name=plan.label.name,
                label_description=plan.label.description or "",
                papers=cluster_papers,
                edges=cluster_edges,
                citation_keys=tuple(sorted(cluster_keys)),
            )
            messages, _ = await load_and_render_review_notes(prompts, notes_inp)
            calls.append((LlmTask.REVIEW_NOTES, list(messages)))
        if plan.clusters:
            placeholder = tuple(
                ClusterNotes(heading=f"Cluster {i + 1}", notes_md="", themes=())
                for i in range(len(plan.clusters))
            )
            rebuild_inp = ReviewRebuildInput(
                label_name=plan.label.name,
                label_description=plan.label.description or "",
                cluster_notes=placeholder,
                current_content_md=plan.current_content_md,
                citation_keys=plan.citation_keys,
            )
            messages, _ = await load_and_render_review_rebuild(prompts, rebuild_inp)
            calls.append((LlmTask.REVIEW_REBUILD, list(messages)))

    price_map = {
        model: ModelPrice(input_per_mtok=p["input_per_mtok"], output_per_mtok=p["output_per_mtok"])
        for model, p in prices.items()
    }
    total_cost = 0.0
    total_chars = 0
    models_used: list[str] = []
    for task, messages in calls:
        chars = sum(len(m["content"]) for m in messages)
        total_chars += chars
        model = models.get(task, DEFAULT_LLM_MODEL)
        models_used.append(model)
        cost = cost_usd(
            model=model,
            input_tokens=chars // CHARACTERS_PER_TOKEN,
            output_tokens=OUTPUT_BUDGET_TOKENS[task],
            prices=price_map,
        )
        total_cost += cost or 0.0
    papers_count = (
        len(plan.new_paper_ids) if plan.mode == ReviewBuildMode.INCREMENTAL else plan.paper_count
    )
    if calls:
        budgets = ", ".join(f"{task.value}: {OUTPUT_BUDGET_TOKENS[task]}" for task, _ in calls)
        basis = (
            f"{len(calls)} rendered call(s) ({plan.mode.value}): {total_chars} prompt characters "
            f"≈ {total_chars // CHARACTERS_PER_TOKEN} input tokens + output budgets ({budgets}), "
            f"priced with {', '.join(sorted(set(models_used)))}"
        )
    else:
        basis = "nothing to build (no papers in scope)"
    return ReviewRebuildResponse(
        estimate_only=True,
        mode=plan.mode,
        papers=papers_count,
        estimated_calls=len(calls),
        estimated_cost_usd=round(total_cost, 6),
        basis=basis,
        run_id=None,
    )
