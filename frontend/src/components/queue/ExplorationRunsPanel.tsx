/**
 * Exploration runs panel: one row per seed paper's exploration run with its counts, a
 * progress bar, and pause/resume/cancel buttons (`POST /exploration-runs/{id}/…`).
 */

import { Link } from "@tanstack/react-router";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  useExplorationRunAction,
  useExplorationRuns,
  type ExplorationRunCounts,
  type ExplorationRunView,
} from "@/components/queue/api";
import { ProgressBar } from "@/components/queue/ProgressBar";
import { formatDateTime } from "@/lib/format";

const ZERO_COUNTS: ExplorationRunCounts = {
  discovered: 0,
  queued: 0,
  ready: 0,
  needs_pdf: 0,
  failed: 0,
  unexplored: 0,
};

function runStateVariant(state: ExplorationRunView["state"]): "default" | "secondary" | "outline" {
  if (state === "active") return "default";
  if (state === "paused") return "secondary";
  return "outline";
}

function RunRow({
  run,
  action,
}: {
  run: ExplorationRunView;
  action: ReturnType<typeof useExplorationRunAction>;
}) {
  const counts = run.counts ?? ZERO_COUNTS;
  const processed = counts.ready + counts.needs_pdf + counts.failed;
  // Papers discovered beyond the max depth (`unexplored`) are not pending work, so they are
  // excluded from the denominator — otherwise the bar could never reach 100% (C1).
  const explorable = Math.max(0, counts.discovered - counts.unexplored);
  const pct = explorable > 0 ? (100 * processed) / explorable : 0;
  const cancellable = run.state === "active" || run.state === "paused";

  return (
    <li className="flex flex-col gap-2 rounded-lg border p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Link
            to="/papers/$paperId"
            params={{ paperId: run.seed_paper.id }}
            className="font-medium hover:underline"
          >
            {run.seed_paper.title ?? "Untitled seed"}
          </Link>
          <Badge variant={runStateVariant(run.state)}>{run.state}</Badge>
        </div>
        <div className="flex items-center gap-2">
          {run.state === "active" && (
            <Button
              variant="outline"
              size="sm"
              disabled={action.isPending}
              onClick={() => void action.mutateAsync({ runId: run.id, action: "pause" })}
            >
              Pause
            </Button>
          )}
          {run.state === "paused" && (
            <Button
              variant="outline"
              size="sm"
              disabled={action.isPending}
              onClick={() => void action.mutateAsync({ runId: run.id, action: "resume" })}
            >
              Resume
            </Button>
          )}
          {cancellable && (
            <Button
              variant="ghost"
              size="sm"
              disabled={action.isPending}
              onClick={() => void action.mutateAsync({ runId: run.id, action: "cancel" })}
            >
              Cancel
            </Button>
          )}
        </div>
      </div>
      <ProgressBar value={pct} label={`${processed} of ${explorable} processed`} />
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground">
        <span>{counts.discovered} discovered</span>
        <span>{counts.queued} queued</span>
        <span>{counts.ready} ready</span>
        <span>{counts.needs_pdf} needs PDF</span>
        <span>{counts.failed} failed</span>
        <span>{counts.unexplored} unexplored (beyond max depth)</span>
        <span>max depth {run.max_depth}</span>
        <span>started {formatDateTime(run.started_at)}</span>
      </div>
    </li>
  );
}

export function ExplorationRunsPanel() {
  const runs = useExplorationRuns();
  const action = useExplorationRunAction();
  const actionError = action.isError ? action.error : null;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Exploration runs</CardTitle>
        <CardDescription>Per-seed reference exploration progress.</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {runs.isPending ? (
          <Skeleton className="h-24 w-full" />
        ) : runs.isError ? (
          <Alert variant="destructive">
            <AlertDescription>{runs.error.message}</AlertDescription>
          </Alert>
        ) : runs.data.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No exploration runs yet — add a paper from the library to start one.
          </p>
        ) : (
          <>
            {actionError !== null && (
              <Alert variant="destructive">
                <AlertDescription>{actionError.message}</AlertDescription>
              </Alert>
            )}
            <ul className="flex flex-col gap-3">
              {runs.data.map((run) => (
                <RunRow key={run.id} run={run} action={action} />
              ))}
            </ul>
          </>
        )}
      </CardContent>
    </Card>
  );
}
