/**
 * Activity (`/queue`; sprint 5 A10, slide 10): the queue as one calm page. The running item as
 * a five-step track with its ticking elapsed time; four numbers (up next, time to empty, LLM cost
 * remaining, concurrency; the counts by state and depth one click away); the next items as a
 * windowed list with Run next / Drop / Retry; the exploration runs and the paused sources below;
 * pause / resume at the top. All data comes from TanStack Query keyed under `queryKeys.queue()` /
 * `explorationRuns()` / `sources()`, which the root's `useEvents()` invalidates on SSE events —
 * no polling — and every block keeps its place while it updates.
 *
 * Sprint 5 S2: admins switch between two views in the header, Queue and Usage (LLM and external
 * API usage, `/queue?view=usage`, loaded lazily); members only have the queue.
 */

import { lazy, Suspense } from "react";
import { useNavigate, useSearch } from "@tanstack/react-router";

import { activityView, activityViewSearch, type ActivityView } from "@/components/queue/activity-view";
import { ExplorationRunsPanel } from "@/components/queue/ExplorationRunsPanel";
import { PausedSources } from "@/components/queue/PausedSources";
import { QueueControls } from "@/components/queue/QueueControls";
import { QueueStats } from "@/components/queue/QueueStats";
import { RunningItemCard } from "@/components/queue/RunningItemCard";
import { UpNextList } from "@/components/queue/UpNextList";
import { UsageSkeleton } from "@/components/queue/UsageSkeleton";
import { useExplorationRuns, useQueueOverview, type QueueOverview } from "@/components/queue/api";
import { SegmentedControl } from "@/components/primitives/segmented-control";
import { SkeletonBlock, SkeletonList } from "@/components/primitives/skeletons";
import { StatusDot } from "@/components/primitives/status-dot";
import { Button } from "@/components/ui/button";
import { useSession } from "@/lib/auth";

const UsageView = lazy(() => import("@/components/queue/UsageView").then((module) => ({ default: module.UsageView })));

const VIEWS: { value: ActivityView; label: string }[] = [
  { value: "queue", label: "Queue" },
  { value: "usage", label: "Usage" },
];

function summary(overview: QueueOverview | undefined): string {
  if (overview === undefined) return "";
  const byState = overview.counts?.by_state ?? {};
  const running = Math.max(overview.running != null ? 1 : 0, byState.running ?? 0);
  const waiting = (byState.queued ?? 0) + (byState.parked ?? 0);
  const next = waiting > 0 ? `${waiting} up next` : "nothing waiting";
  if (overview.paused) return `Paused · ${next}`;
  if (running > 0) return `Running · ${running} now, ${next}`;
  return `Idle · ${next}`;
}

function ActivitySkeleton() {
  return (
    <div role="status" aria-label="Loading activity" className="flex flex-col gap-7 motion-safe:animate-pulse">
      <div className="flex flex-col gap-3 rounded-lg bg-surface px-5 py-[18px] shadow-sm">
        <SkeletonBlock className="h-3 w-40" />
        <SkeletonBlock className="h-5 w-[82%]" />
        <SkeletonBlock className="h-3 w-[56%]" />
        <div className="mt-2 grid grid-cols-5 gap-1.5">
          {[0, 1, 2, 3, 4].map((index) => (
            <SkeletonBlock key={index} className="h-1" />
          ))}
        </div>
      </div>
      <div className="grid grid-cols-2 gap-6 px-1 sm:grid-cols-4">
        {[0, 1, 2, 3].map((index) => (
          <div key={index} className="flex flex-col gap-2">
            <SkeletonBlock className="h-5 w-12" />
            <SkeletonBlock className="h-2.5 w-24" />
          </div>
        ))}
      </div>
      <SkeletonList rows={5} label="Loading the queue" />
    </div>
  );
}

/** The queue view's body: running item, numbers, up next, runs and paused sources. */
function QueueBody({ overview }: { overview: ReturnType<typeof useQueueOverview> }) {
  const runs = useExplorationRuns();
  if (overview.isPending) return <ActivitySkeleton />;
  if (overview.isError) {
    return (
      <div role="alert" className="flex flex-wrap items-center gap-3 rounded-lg bg-danger-soft px-4 py-3 text-[0.8125rem] text-danger">
        <span>
          <span className="font-semibold">Could not load the queue.</span> {overview.error.message}
        </span>
        <Button variant="outline" size="sm" className="ml-auto h-7" onClick={() => void overview.refetch()}>
          Try again
        </Button>
      </div>
    );
  }
  return (
    <>
      <RunningItemCard overview={overview.data} runs={runs.data} />
      <QueueStats overview={overview.data} />
      <UpNextList overview={overview.data} runs={runs.data} />
      <ExplorationRunsPanel />
      <PausedSources />
    </>
  );
}

export function QueuePage() {
  const session = useSession();
  const isAdmin = session.data?.role === "admin";
  const search = useSearch({ strict: false }) as Record<string, unknown>;
  const navigate = useNavigate();
  const view = activityView(search, isAdmin);
  const overview = useQueueOverview();
  const data = overview.data;

  return (
    <section className="mx-auto flex w-full max-w-(--width-column) flex-col gap-7 pt-2 pb-10">
      <header className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <h1 className="font-serif text-page font-semibold tracking-[-0.01em] text-ink">Activity</h1>
        <p className="min-h-5 pt-1.5 text-sm text-ink-2" data-testid="activity-summary">
          {view === "usage" ? "LLM and external APIs" : summary(data)}
        </p>
        <div className="ml-auto flex items-center gap-3">
          {isAdmin && (
            <SegmentedControl
              aria-label="Activity view"
              value={view}
              onValueChange={(next) => void navigate({ to: "/queue", search: activityViewSearch(next) })}
              options={VIEWS}
            />
          )}
          {view === "queue" && <QueueControls overview={data ?? null} />}
        </div>
      </header>

      {view === "queue" && data?.paused && (
        <div role="status" className="-mt-3 flex gap-2.5 rounded-lg bg-amber-soft px-4 py-3 text-[0.8125rem] text-amber-ink">
          <StatusDot tone="amber" className="relative top-[6px]" />
          <p>
            <span className="font-semibold">Queue paused</span>
            {data.paused_reason != null && data.paused_reason !== "" ? ` — Reason: ${data.paused_reason}.` : "."}{" "}
            <span className="text-ink-2">
              The running item finishes its current step, then nothing new starts until you resume.
            </span>
          </p>
        </div>
      )}

      {view === "usage" ? (
        <Suspense fallback={<UsageSkeleton />}>
          <UsageView />
        </Suspense>
      ) : (
        <QueueBody overview={overview} />
      )}
    </section>
  );
}
