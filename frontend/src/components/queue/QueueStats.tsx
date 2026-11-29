/**
 * Queue stats card: counts by state and by depth (`QueueOverview.counts`), plus the ETA from
 * `eta_seconds` in human-readable form, the estimated remaining LLM cost and the dispatcher
 * concurrency (design §6.7).
 */

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import type { QueueItemState, QueueOverview } from "@/components/queue/api";
import { formatCost, formatEta } from "@/components/queue/format";
import { QueueStateBadge } from "@/components/queue/QueueStateBadge";

/** Display order for the by-state counts; unknown states sort after these, alphabetically. */
const STATE_ORDER: QueueItemState[] = ["running", "queued", "parked", "failed", "done", "cancelled"];

export function QueueStats({ overview }: { overview: QueueOverview }) {
  const byState = overview.counts?.by_state ?? {};
  const byDepth = overview.counts?.by_depth ?? {};

  const known = STATE_ORDER.filter((state) => byState[state] !== undefined);
  const extra = Object.keys(byState)
    .filter((state) => !known.includes(state as QueueItemState))
    .sort();
  const stateEntries = [...known, ...extra] as QueueItemState[];

  const depthEntries = Object.entries(byDepth).sort(
    ([a], [b]) => Number(a) - Number(b),
  );

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Overview</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        <div className="flex flex-wrap gap-x-6 gap-y-1 text-sm">
          <span>
            Status{" "}
            <span className="font-medium">
              {overview.paused ? "paused" : overview.running != null ? "running" : "idle"}
            </span>
          </span>
          <span>
            Concurrency <span className="font-medium">{overview.concurrency}</span>
          </span>
          <span>
            ETA <span className="font-medium">{formatEta(overview.eta_seconds)}</span>
          </span>
          <span>
            Est. LLM cost{" "}
            <span className="font-medium">{formatCost(overview.estimated_cost_usd)}</span>
          </span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm text-muted-foreground">By state</span>
          {stateEntries.length === 0 && <span className="text-sm text-muted-foreground">—</span>}
          {stateEntries.map((state) => (
            <QueueStateBadge key={state} state={state} count={byState[state]} />
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm text-muted-foreground">By depth</span>
          {depthEntries.length === 0 && <span className="text-sm text-muted-foreground">—</span>}
          {depthEntries.map(([depth, count]) => (
            <Badge key={depth} variant="secondary">
              depth {depth}: {count}
            </Badge>
          ))}
        </div>
      </CardContent>
    </Card>
  );
}
