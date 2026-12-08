/**
 * "Now" (A10, slide 10): the item the dispatcher is working on, its current step (with the
 * analyze sub-step, from the live `analysis.substep` events), the elapsed time ticking
 * client-side from `started_at`, where it came from, and the five-step track. When more items
 * run at once, a line says so. The item itself refreshes over SSE; the card keeps its height.
 */

import { Link } from "@tanstack/react-router";
import { useState } from "react";

import { useLiveEvent } from "@/components/layout/live-events";
import { LiveRing } from "@/components/layout/live-ring";
import type { ExplorationRunView, QueueOverview } from "@/components/queue/api";
import { formatClock } from "@/components/queue/format";
import { formatFullTime, formatQueueTime, kindLabel, originPhrase } from "@/components/queue/queue-labels";
import { describeStep } from "@/components/queue/step-track";
import { StepTrack } from "@/components/queue/StepTrack";
import { useNow } from "@/components/queue/use-now";
import { useCurrentUser } from "@/lib/auth";

export function RunningItemCard({
  overview,
  runs,
}: {
  overview: QueueOverview;
  runs: readonly ExplorationRunView[] | undefined;
}) {
  const now = useNow(1000);
  const currentUser = useCurrentUser();
  const running = overview.running ?? null;
  // The analyze sub-step, keyed by the item it belongs to so an earlier item's never shows.
  const [substepFor, setSubstepFor] = useState<{ itemId: string; substep: string } | null>(null);
  useLiveEvent((event) => {
    if (event.type === "analysis.substep") setSubstepFor({ itemId: event.item_id, substep: event.substep });
  });

  const runningCount = Math.max(running === null ? 0 : 1, overview.counts?.by_state?.running ?? 0);
  const othersRunning = runningCount - (running === null ? 0 : 1);

  if (running === null) {
    return (
      <section aria-label="Running now" className="rounded-lg bg-surface px-5 py-[18px] shadow-sm">
        <p className="caps">Now</p>
        <p className="mt-2 text-[0.84375rem] text-ink-2">
          Nothing is running right now{overview.paused ? " — the queue is paused" : ""}.
        </p>
      </section>
    );
  }

  const substep =
    running.current_step === "analyze" && substepFor?.itemId === running.id ? substepFor.substep : null;
  const elapsed = running.started_at != null ? (now - new Date(running.started_at).getTime()) / 1000 : null;
  const meta = [
    running.kind === "process" ? null : kindLabel(running.kind),
    originPhrase(running, runs, currentUser?.id),
    `depth ${running.depth}`,
    `priority ${running.priority}`,
    running.attempts > 1 ? `attempt ${running.attempts}` : null,
    running.started_at != null ? `started ${formatQueueTime(running.started_at, now)}` : null,
  ].filter((part): part is string => part !== null);

  return (
    <section aria-label="Running now" className="rounded-lg bg-surface px-5 py-[18px] shadow-sm">
      <div className="flex items-center gap-2.5 text-[0.8125rem] text-ink-2">
        <span className="caps">Now</span>
        <LiveRing />
        <span className="min-w-0 truncate" data-testid="running-step">
          {describeStep(running.current_step, substep)}
        </span>
        <span
          className="ml-auto text-[0.84375rem] font-semibold text-ink tabular-nums"
          title={running.started_at != null ? `Started ${formatFullTime(running.started_at)}` : undefined}
        >
          <span className="sr-only">Elapsed </span>
          {elapsed !== null ? formatClock(elapsed) : "—"}
        </span>
      </div>
      <h2 className="mt-2.5 font-serif text-[1.3125rem] leading-[1.6875rem] font-semibold tracking-[-0.005em] text-ink">
        <Link
          to="/papers/$paperId"
          params={{ paperId: running.paper.id }}
          className="rounded-xs outline-none hover:underline hover:decoration-line-strong hover:underline-offset-4 focus-visible:ring-2 focus-visible:ring-ring/50"
        >
          {running.paper.title ?? "Untitled paper"}
        </Link>
      </h2>
      <p className="mt-1 truncate text-[0.8125rem] text-ink-2">{meta.join(" · ")}</p>
      {running.last_error != null && (
        <p className="mt-1 line-clamp-2 text-[0.8125rem] text-danger">{running.last_error}</p>
      )}
      <StepTrack step={running.current_step} substep={substep} />
      {othersRunning > 0 && (
        <p className="mt-4 flex items-center gap-2.5 border-t border-line pt-3.5 text-[0.8125rem] text-ink-2">
          <LiveRing size={12} />
          {othersRunning === 1 ? "1 more item running at the same time" : `${othersRunning} more items running at the same time`}
        </p>
      )}
    </section>
  );
}
