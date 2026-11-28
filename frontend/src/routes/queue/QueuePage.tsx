/**
 * Queue page (`/queue`, T11): the running item with its current step and a client-side
 * ticking elapsed time, global pause/resume controls, counts by state and depth, the ETA,
 * paused sources (circuit breakers), the next items with run-next/drop/retry, and the
 * exploration-runs panel. All data comes from TanStack Query keyed under
 * `queryKeys.queue()` / `explorationRuns()` / `sources()`, which T9's `useEvents()`
 * invalidates on SSE events — no polling.
 */

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Skeleton } from "@/components/ui/skeleton";
import { ExplorationRunsPanel } from "@/components/queue/ExplorationRunsPanel";
import { PausedSourcesAlert } from "@/components/queue/PausedSourcesAlert";
import { QueueControls } from "@/components/queue/QueueControls";
import { QueueItemsTable } from "@/components/queue/QueueItemsTable";
import { QueueStats } from "@/components/queue/QueueStats";
import { RunningItemCard } from "@/components/queue/RunningItemCard";
import { useQueueOverview } from "@/components/queue/api";

export function QueuePage() {
  const overview = useQueueOverview();

  return (
    <section className="flex flex-col gap-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Queue</h1>
          <p className="text-sm text-muted-foreground">
            Papers are processed one at a time, highest priority first. This view updates live.
          </p>
        </div>
        <QueueControls overview={overview.data ?? null} />
      </div>
      {overview.isPending ? (
        <Skeleton className="h-96 w-full" />
      ) : overview.isError ? (
        <Alert variant="destructive">
          <AlertTitle>Could not load the queue</AlertTitle>
          <AlertDescription>{overview.error.message}</AlertDescription>
        </Alert>
      ) : (
        <>
          {overview.data.paused && (
            <Alert>
              <AlertTitle>Queue paused</AlertTitle>
              <AlertDescription>
                {overview.data.paused_reason != null && overview.data.paused_reason !== ""
                  ? `Reason: ${overview.data.paused_reason}. `
                  : ""}
                The running item finishes its current step, then nothing new starts until you
                resume.
              </AlertDescription>
            </Alert>
          )}
          <RunningItemCard overview={overview.data} />
          <QueueStats overview={overview.data} />
          <PausedSourcesAlert />
          <QueueItemsTable overview={overview.data} />
          <ExplorationRunsPanel />
        </>
      )}
    </section>
  );
}
