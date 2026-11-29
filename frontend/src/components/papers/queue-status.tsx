/**
 * Queue status on the paper page (design §6.7): the paper's open `queue_items` row — state,
 * current step, position among the pending items, priority, depth, attempts and last error —
 * or, new in this round, its most recent `failed` row, so the page shows "Failed: <error>" with
 * a retry. A paper has at most one open item (`uq_queue_items_open_paper`), so this panel is
 * the paper's queue items list; a queued/parked item also gets a "Run next" button (the same
 * `PATCH /queue/items/{id}` with a top priority as the queue page's action, priority from the
 * same `bumpPriority` rule).
 *
 * `QueueStatusStrip` is the prominent one-line strip at the top of the page ("Queued — position
 * N in the queue", "Processing — step X" with the current analyze sub-step, "Waiting for a
 * PDF", "Failed: <error>"). Both refresh live: `queue.item`/`queue.step` events invalidate the
 * paper detail (positions also shift when other papers' items are claimed), `analysis.substep`
 * events drive the sub-step shown during `analyze`, and `paper.status` events invalidate every
 * papers query — no reload needed.
 */

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { ANALYSIS_SUBSTEP_LABELS } from "@/components/papers/analysis";
import { bumpPriority, usePatchQueueItem, useQueueOverview } from "@/components/queue/api";
import type { PaperQueueStatus } from "@/components/papers/use-papers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { queryKeys } from "@/lib/query-keys";
import { useEvents } from "@/lib/use-events";
import { formatDateTime } from "@/lib/format";
import { CircleAlertIcon, ClockIcon, LoaderCircleIcon } from "lucide-react";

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

// --------------------------------------------------------------------------- status strip
// ---------------------------------------------------------------------------

/** The one-line status the strip shows for a queue item, plus its icon. */
function stripStatus(
  queue: PaperQueueStatus,
  substep: string | null,
): { icon: React.ReactNode; text: string; tone: "queued" | "running" | "parked" | "failed" } {
  switch (queue.state) {
    case "queued":
      return {
        icon: <ClockIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden />,
        text:
          queue.position != null
            ? `Queued — position ${queue.position} in the queue`
            : "Queued — not claimable right now (run paused or retry backoff)",
        tone: "queued",
      };
    case "running": {
      const step = queue.current_step ?? "starting";
      const substepLabel =
        step === "analyze" && substep != null
          ? ` · ${ANALYSIS_SUBSTEP_LABELS[substep] ?? substep}`
          : "";
      return {
        icon: (
          <LoaderCircleIcon className="size-4 shrink-0 animate-spin text-blue-600 dark:text-blue-400" aria-hidden />
        ),
        text: `Processing — ${step}${substepLabel}`,
        tone: "running",
      };
    }
    case "parked":
      return {
        icon: <ClockIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden />,
        text: "Waiting for a PDF",
        tone: "parked",
      };
    case "failed":
      return {
        icon: <CircleAlertIcon className="size-4 shrink-0 text-destructive" aria-hidden />,
        text: `Failed: ${queue.last_error ?? "unknown error"}`,
        tone: "failed",
      };
    default:
      return {
        icon: <ClockIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden />,
        text: STATE_LABELS[queue.state],
        tone: "queued",
      };
  }
}

const STRIP_TONE_CLASS: Record<string, string> = {
  queued: "border-border bg-muted/40",
  running: "border-blue-500/40 bg-blue-500/10",
  parked: "border-border bg-muted/40",
  failed: "border-destructive/50 bg-destructive/10",
};

/**
 * The prominent status strip at the top of the paper page (PP polish round): what the paper is
 * doing in the queue right now, with its actions — "Run next" for a queued item, "Retry" for a
 * failed one. Updates live from SSE without a reload: every `queue.item`/`queue.step` event
 * invalidates the paper detail (the refetched `queue` is the source of truth; positions also
 * shift when other papers' items move), `analysis.substep` events for this paper set the
 * sub-step shown while `analyze` runs, and `paper.status` events invalidate the papers queries
 * (handled by `lib/events.ts`).
 */
export function QueueStatusStrip({
  paperId,
  queue,
}: {
  paperId: string;
  queue: PaperQueueStatus | null;
}) {
  const queryClient = useQueryClient();
  // The current analyze sub-step, keyed by the queue item it belongs to (so a stale sub-step of
  // a previous run is never shown for a new item); only displayed while this item runs analyze.
  const [substepFor, setSubstepFor] = useState<{ itemId: string; substep: string } | null>(null);
  const patchItem = usePatchQueueItem();
  const overview = useQueueOverview();

  useEvents({
    onEvent: (event) => {
      if (event.type === "queue.item" || event.type === "queue.step") {
        // Any queue change can move this paper's position (other items claimed/bumped), so
        // refresh the paper detail on every queue event.
        void queryClient.invalidateQueries({ queryKey: queryKeys.papers.detail(paperId) });
        if (event.paper_id === paperId) {
          if (event.type === "queue.item" && event.state !== "running") setSubstepFor(null);
          if (event.type === "queue.step" && event.step !== "analyze") setSubstepFor(null);
        }
      }
      if (event.type === "analysis.substep" && event.paper_id === paperId) {
        setSubstepFor({ itemId: event.item_id, substep: event.substep });
      }
    },
  });

  const analyzing = queue?.state === "running" && queue.current_step === "analyze";
  const substep =
    analyzing && substepFor != null && substepFor.itemId === queue?.item_id
      ? substepFor.substep
      : null;

  if (queue === null) return null;
  const status = stripStatus(queue, substep);

  return (
    <div
      data-testid="queue-status-strip"
      data-queue-state={queue.state}
      className={`flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border px-4 py-3 ${STRIP_TONE_CLASS[status.tone]}`}
    >
      {status.icon}
      <span className="text-sm font-medium" data-testid="queue-status-strip-text">
        {status.text}
      </span>
      {queue.state === "queued" && (
        <Button
          variant="outline"
          size="sm"
          className="ml-auto"
          disabled={patchItem.isPending}
          title="Move to the front of the queue"
          onClick={() =>
            void patchItem
              .mutateAsync({
                itemId: queue.item_id,
                patch: { priority: bumpPriority(overview.data) },
              })
              .then(() =>
                queryClient.invalidateQueries({ queryKey: queryKeys.papers.detail(paperId) }),
              )
          }
        >
          Run next
        </Button>
      )}
      {queue.state === "failed" && (
        <Button
          variant="outline"
          size="sm"
          className="ml-auto"
          disabled={patchItem.isPending}
          title="Re-enqueue the failed item at its original priority"
          onClick={() =>
            void patchItem
              .mutateAsync({ itemId: queue.item_id, patch: {} })
              .then(() =>
                queryClient.invalidateQueries({ queryKey: queryKeys.papers.detail(paperId) }),
              )
          }
        >
          Retry
        </Button>
      )}
      {patchItem.isError && (
        <span className="text-xs text-destructive" role="alert">
          {patchItem.error.message}
        </span>
      )}
    </div>
  );
}
