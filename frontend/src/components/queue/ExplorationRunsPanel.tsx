/**
 * Exploration runs (A10, slide 10): one row per seed paper's run with its progress, pause /
 * resume and cancel (`POST /exploration-runs/{id}/…`), and its full counts one click away
 * (the row's Details disclosure: discovered, queued, ready, needs PDF, failed, beyond the max
 * depth, the max depth and when it started).
 */

import { Link } from "@tanstack/react-router";
import { ChevronDown, Pause, Play, X } from "lucide-react";
import { useId, useState } from "react";

import { SkeletonBlock } from "@/components/primitives/skeletons";
import {
  useExplorationRunAction,
  useExplorationRuns,
  type ExplorationRunCounts,
  type ExplorationRunView,
} from "@/components/queue/api";
import { ProgressBar } from "@/components/queue/ProgressBar";
import { formatFullTime, shortTitle } from "@/components/queue/queue-labels";
import { cn } from "@/lib/utils";

const ZERO_COUNTS: ExplorationRunCounts = {
  discovered: 0,
  queued: 0,
  ready: 0,
  needs_pdf: 0,
  failed: 0,
  unexplored: 0,
};

const ICON_BUTTON =
  "grid size-7 shrink-0 place-items-center rounded-sm text-ink-2 outline-none transition-colors duration-(--duration-fast) hover:bg-ink/[0.06] hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/50 disabled:pointer-events-none disabled:opacity-50";

/** Processed and explorable papers of a run (C1): papers beyond the max depth are not pending
 * work, so they leave the denominator and the bar can reach 100 %. */
function runProgress(counts: ExplorationRunCounts | null | undefined) {
  const c = counts ?? ZERO_COUNTS;
  const processed = c.ready + c.needs_pdf + c.failed;
  const explorable = Math.max(0, c.discovered - c.unexplored);
  return { processed, explorable, pct: explorable > 0 ? (100 * processed) / explorable : 0 };
}

function RunRow({ run, action }: { run: ExplorationRunView; action: ReturnType<typeof useExplorationRunAction> }) {
  const [open, setOpen] = useState(false);
  const detailsId = useId();
  const counts = run.counts ?? ZERO_COUNTS;
  const { processed, explorable, pct } = runProgress(counts);
  const cancellable = run.state === "active" || run.state === "paused";
  const title = run.seed_paper.title ?? "Untitled seed";
  const act = (kind: "pause" | "resume" | "cancel") => {
    void action.mutateAsync({ runId: run.id, action: kind }).catch(() => {
      // Shown above the runs via action.error.
    });
  };

  return (
    <li className="border-t border-line" data-run={run.id} data-state={run.state}>
      {/* Fixed columns for the count and the actions, so every run's bar starts at the same x. */}
      <div className="grid min-h-12 grid-cols-[minmax(0,1fr)_minmax(5rem,14rem)_11.5rem_5.25rem] items-center gap-x-4 py-1.5">
        <Link
          to="/papers/$paperId"
          params={{ paperId: run.seed_paper.id }}
          title={title}
          className="truncate font-serif text-base text-ink outline-none hover:underline hover:decoration-line-strong hover:underline-offset-4 focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          {shortTitle(title)}
        </Link>
        <ProgressBar value={pct} label={`${title}: ${processed} of ${explorable} references processed`} />
        <span className="flex items-center gap-2 text-[0.8125rem] whitespace-nowrap text-ink-2 tabular-nums">
          {processed} of {explorable} references
          {run.state !== "active" && (
            <span
              className={cn(
                "rounded-xs px-1.5 text-[0.6875rem] leading-5 font-semibold",
                run.state === "paused" ? "bg-amber-soft text-amber-ink" : "bg-surface-sunk text-ink-2",
              )}
            >
              {run.state}
            </span>
          )}
        </span>
        <span className="flex items-center justify-end gap-0.5">
          {run.state === "active" && (
            <button type="button" aria-label="Pause" title="Pause this exploration" className={ICON_BUTTON} disabled={action.isPending} onClick={() => act("pause")}>
              <Pause aria-hidden className="size-3.5" />
            </button>
          )}
          {run.state === "paused" && (
            <button type="button" aria-label="Resume" title="Resume this exploration" className={ICON_BUTTON} disabled={action.isPending} onClick={() => act("resume")}>
              <Play aria-hidden className="size-3.5" />
            </button>
          )}
          {cancellable && (
            <button type="button" aria-label="Cancel" title="Cancel this exploration" className={ICON_BUTTON} disabled={action.isPending} onClick={() => act("cancel")}>
              <X aria-hidden className="size-3.5" />
            </button>
          )}
          <button
            type="button"
            aria-label="Details"
            aria-expanded={open}
            aria-controls={open ? detailsId : undefined}
            title={open ? "Hide the counts" : "Show the counts"}
            className={ICON_BUTTON}
            onClick={() => setOpen((value) => !value)}
          >
            <ChevronDown
              aria-hidden
              className={cn("size-3.5 transition-transform duration-(--duration-base) ease-out", open && "rotate-180")}
            />
          </button>
        </span>
      </div>
      {open && (
      <p
        id={detailsId}
        className="flex flex-wrap gap-x-3 gap-y-1 pb-3 text-xs text-ink-2 motion-safe:animate-in motion-safe:fade-in-0 motion-safe:slide-in-from-top-1 motion-safe:duration-(--duration-base)"
      >
        <span>{counts.discovered} discovered</span>
        <span>{counts.queued} queued</span>
        <span>{counts.ready} ready</span>
        <span>{counts.needs_pdf} needs PDF</span>
        <span>{counts.failed} failed</span>
        <span>{counts.unexplored} unexplored (beyond max depth)</span>
        <span>max depth {run.max_depth}</span>
        <span>started {formatFullTime(run.started_at)}</span>
      </p>
      )}
    </li>
  );
}

export function ExplorationRunsPanel() {
  const runs = useExplorationRuns();
  const action = useExplorationRunAction();
  const headingId = useId();

  return (
    <section aria-labelledby={headingId} className="flex flex-col">
      <h2 id={headingId} className="pb-2.5 text-[0.9375rem] font-semibold text-ink">
        Exploration runs
      </h2>
      {action.isError && (
        <p role="alert" className="mb-2 rounded-sm bg-danger-soft px-3 py-2 text-[0.8125rem] text-danger">
          {action.error.message}
        </p>
      )}
      {runs.isPending ? (
        <div role="status" aria-label="Loading exploration runs" className="border-t border-line">
          {[0, 1].map((index) => (
            <div key={index} className="flex h-12 items-center gap-4 border-b border-line">
              <SkeletonBlock className="h-3.5" style={{ width: `${40 - index * 8}%` }} />
              <SkeletonBlock className="ml-auto h-1 w-40" />
            </div>
          ))}
        </div>
      ) : runs.isError ? (
        <p role="alert" className="border-t border-line py-3 text-[0.8125rem] text-danger">
          {runs.error.message}
        </p>
      ) : runs.data.length === 0 ? (
        <p className="border-t border-line py-3 text-[0.8125rem] text-ink-2">
          No exploration runs yet — add a paper from the library to start one.
        </p>
      ) : (
        <ul className="border-b border-line">
          {runs.data.map((run) => (
            <RunRow key={run.id} run={run} action={action} />
          ))}
        </ul>
      )}
    </section>
  );
}
