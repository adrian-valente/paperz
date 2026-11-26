/**
 * Running-item card: the one paper currently being processed, its current step, and the
 * elapsed time ticking client-side from the item's `started_at` (design §6.7 "the running
 * item with current_step and elapsed time"). The item data itself refreshes via SSE.
 */

import { Link } from "@tanstack/react-router";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import type { QueueOverview } from "@/components/queue/api";
import { formatDuration } from "@/components/queue/format";
import { QueueStateBadge } from "@/components/queue/QueueStateBadge";
import { useNow } from "@/components/queue/use-now";

export function RunningItemCard({ overview }: { overview: QueueOverview }) {
  const now = useNow(1000);
  const running = overview.running ?? null;
  const elapsedSeconds =
    running?.started_at != null ? (now - new Date(running.started_at).getTime()) / 1000 : null;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Running now</CardTitle>
        <CardDescription>The single item the dispatcher is working on.</CardDescription>
      </CardHeader>
      <CardContent>
        {running === null ? (
          <p className="text-sm text-muted-foreground">
            Nothing is running right now{overview.paused ? " — the queue is paused" : ""}.
          </p>
        ) : (
          <div className="flex flex-col gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <Link
                to="/papers/$paperId"
                params={{ paperId: running.paper.id }}
                className="font-medium hover:underline"
              >
                {running.paper.title ?? "Untitled paper"}
              </Link>
              <QueueStateBadge state={running.state} />
              <Badge variant="outline">step: {running.current_step ?? "starting"}</Badge>
            </div>
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted-foreground">
              <span>
                Elapsed{" "}
                <span className="font-medium text-foreground">
                  {elapsedSeconds !== null ? formatDuration(elapsedSeconds) : "—"}
                </span>
              </span>
              <span>priority {running.priority}</span>
              <span>depth {running.depth}</span>
              <span>attempt {running.attempts}</span>
            </div>
            {running.last_error != null && (
              <p className="text-sm text-destructive">{running.last_error}</p>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
