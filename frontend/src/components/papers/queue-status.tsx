/**
 * Queue status panel for the paper page (design §6.7): the paper's non-terminal `queue_items`
 * row — state, current step, position among the pending items, priority, depth, attempts and
 * last error. A paper has at most one open item (`uq_queue_items_open_paper`), so this panel is
 * the paper's queue items list; a queued/parked item also gets a "Run next" button (the same
 * `PATCH /queue/items/{id}` with a top priority as the queue page's action, priority from the
 * same `bumpPriority` rule). Refreshed live because `queue.item`/`queue.step` events invalidate
 * `["queue"]` and `paper.status` events invalidate the paper detail.
 */

import { bumpPriority, usePatchQueueItem, useQueueOverview } from "@/components/queue/api";
import type { PaperQueueStatus } from "@/components/papers/use-papers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { formatDateTime } from "@/lib/format";

const STATE_LABELS: Record<PaperQueueStatus["state"], string> = {
  queued: "Queued",
  running: "Running",
  done: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
  parked: "Parked",
};

const KIND_LABELS: Record<PaperQueueStatus["kind"], string> = {
  process: "Process",
  reprocess: "Reprocess",
  resume_after_pdf: "Resume after PDF upload",
};

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-4 text-sm">
      <dt className="shrink-0 text-muted-foreground">{label}</dt>
      <dd className="text-right">{children}</dd>
    </div>
  );
}

export function QueueStatusPanel({ queue }: { queue: PaperQueueStatus | null }) {
  const patchItem = usePatchQueueItem();
  const overview = useQueueOverview();
  const canRunNext = queue !== null && (queue.state === "queued" || queue.state === "parked");

  return (
    <Card>
      <CardHeader>
        <CardTitle>Queue status</CardTitle>
      </CardHeader>
      <CardContent>
        {queue === null ? (
          <p className="text-sm text-muted-foreground">
            Not in the queue — the paper has no pending or running item.
          </p>
        ) : (
          <div className="flex flex-col gap-3">
            <dl className="flex flex-col gap-1.5">
              <Row label="State">
                <Badge
                  variant="outline"
                  className={
                    queue.state === "running"
                      ? "border-blue-500/40 text-blue-700 dark:text-blue-400"
                      : queue.state === "failed"
                        ? "border-destructive/50 text-destructive"
                        : ""
                  }
                >
                  {STATE_LABELS[queue.state]}
                </Badge>
              </Row>
              {queue.current_step != null && (
                <Row label="Current step">
                  <code className="text-xs">{queue.current_step}</code>
                </Row>
              )}
              {queue.position != null && (
                <Row label="Position in queue">#{queue.position} pending</Row>
              )}
              <Row label="Priority">{queue.priority}</Row>
              <Row label="Depth">{queue.depth}</Row>
              <Row label="Kind">{KIND_LABELS[queue.kind]}</Row>
              {queue.attempts > 0 && <Row label="Attempts">{queue.attempts}</Row>}
              <Row label="Enqueued at">{formatDateTime(queue.enqueued_at)}</Row>
              {queue.started_at != null && <Row label="Started at">{formatDateTime(queue.started_at)}</Row>}
              {queue.last_error != null && (
                <Row label="Last error">
                  <span className="text-destructive">{queue.last_error}</span>
                </Row>
              )}
            </dl>
            {canRunNext && (
              <div className="flex items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={patchItem.isPending}
                  title="Move to the front of the queue"
                  onClick={() =>
                    void patchItem.mutateAsync({
                      itemId: queue.item_id,
                      patch: { priority: bumpPriority(overview.data) },
                    })
                  }
                >
                  Run next
                </Button>
                {patchItem.isError && (
                  <span className="text-xs text-destructive">{patchItem.error.message}</span>
                )}
              </div>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
