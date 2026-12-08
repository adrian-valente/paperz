/**
 * The Processing row of the paper page (A3 Record group; design §6.7): the paper's lifecycle
 * status and PDF status, its open `queue_items` row — state, current step (with the live analyze
 * sub-step track), position among the pending items, priority, depth, kind, attempts, enqueued and
 * started times, last error — or its most recent `failed` row, and the actions: Run next for a
 * queued or parked item (the queue page's `PATCH /queue/items/{id}` with a top priority, the same
 * `bumpPriority` rule), Retry for a failed one, and Reprocess (all steps or one).
 *
 * `RunNextButton` and `RetryQueueItemButton` are shared with the status line (A4). Both refresh
 * the paper detail after the PATCH; the live refresh on queue events is `usePaperLive`.
 */

import type { ComponentProps, ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { CheckIcon } from "lucide-react";

import { formatRelativeTime } from "@/components/annotations/format";
import { ANALYSIS_SUBSTEPS, ANALYSIS_SUBSTEP_LABELS, analysisSubstepIndex, runningStepLabel } from "@/components/papers/analysis";
import { formatLongDate, paperStatusWord } from "@/components/papers/paper-previews";
import { KV_ROW, LINK, PANEL_FOOT, SMALL_BUTTON } from "@/components/papers/paper-ui";
import { ReprocessMenu } from "@/components/papers/reprocess-menu";
import type { PaperDetail, PaperQueueStatus, PdfStatus } from "@/components/papers/use-papers";
import { StatusDot, type StatusTone } from "@/components/primitives/status-dot";
import { bumpPriority, usePatchQueueItem, useQueueOverview } from "@/components/queue/api";
import { Button } from "@/components/ui/button";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";

const STATE_LABELS: Record<PaperQueueStatus["state"], string> = {
  queued: "Queued",
  running: "Running",
  done: "Done",
  failed: "Failed",
  cancelled: "Cancelled",
  parked: "Waiting for a PDF",
};

const STATE_TONES: Record<PaperQueueStatus["state"], StatusTone> = {
  queued: "muted",
  running: "accent",
  done: "accent",
  failed: "danger",
  cancelled: "muted",
  parked: "amber",
};

const KIND_LABELS: Record<PaperQueueStatus["kind"], string> = {
  process: "Process",
  reprocess: "Reprocess",
  resume_after_pdf: "Resume after PDF upload",
};

const PDF_STATUS_LABELS: Record<PdfStatus, string> = {
  unknown: "Not searched yet",
  searching: "Searching",
  found: "Found",
  not_found: "Not found",
  uploaded: "Uploaded",
};

function Kv({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className={KV_ROW}>
      <dt className="text-ink-2">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
      <span />
    </div>
  );
}

/** A queue action as a small button (panel) or an accent link (status line). */
function QueueActionButton({
  variant,
  ...props
}: { variant: "button" | "link" } & ComponentProps<"button">) {
  if (variant === "link") return <button type="button" className={LINK} {...props} />;
  return <Button type="button" variant="outline" className={SMALL_BUTTON} {...props} />;
}

/** Moves a queued or parked item to the front of the queue. */
export function RunNextButton({
  paperId,
  queue,
  variant = "button",
}: {
  paperId: string;
  queue: PaperQueueStatus;
  variant?: "button" | "link";
}) {
  const queryClient = useQueryClient();
  const patchItem = usePatchQueueItem();
  const overview = useQueueOverview();
  return (
    <>
      <QueueActionButton
        variant={variant}
        disabled={patchItem.isPending}
        title="Move to the front of the queue"
        onClick={() =>
          void patchItem
            .mutateAsync({ itemId: queue.item_id, patch: { priority: bumpPriority(overview.data) } })
            .then(() => queryClient.invalidateQueries({ queryKey: queryKeys.papers.detail(paperId) }))
            .catch(() => undefined)
        }
      >
        Run next
      </QueueActionButton>
      {patchItem.isError && (
        <span className="text-xs text-danger" role="alert">
          {patchItem.error.message}
        </span>
      )}
    </>
  );
}

/** Re-enqueues a failed item at its original priority. */
export function RetryQueueItemButton({
  paperId,
  queue,
  variant = "button",
}: {
  paperId: string;
  queue: PaperQueueStatus;
  variant?: "button" | "link";
}) {
  const queryClient = useQueryClient();
  const patchItem = usePatchQueueItem();
  return (
    <>
      <QueueActionButton
        variant={variant}
        disabled={patchItem.isPending}
        title="Re-enqueue the failed item at its original priority"
        onClick={() =>
          void patchItem
            .mutateAsync({ itemId: queue.item_id, patch: {} })
            .then(() => queryClient.invalidateQueries({ queryKey: queryKeys.papers.detail(paperId) }))
            .catch(() => undefined)
        }
      >
        Retry
      </QueueActionButton>
      {patchItem.isError && (
        <span className="text-xs text-danger" role="alert">
          {patchItem.error.message}
        </span>
      )}
    </>
  );
}

/** The seven analyze sub-steps as a track: done, running (live from SSE), to do. */
export function AnalysisSubstepTrack({ substep }: { substep: string | null }) {
  const current = substep === null ? -1 : analysisSubstepIndex(substep);
  return (
    <ol className="my-2 grid grid-cols-2 gap-x-4 gap-y-1 text-[0.78125rem] text-ink-2 sm:grid-cols-4" data-testid="analysis-substeps">
      {ANALYSIS_SUBSTEPS.map((name, index) => {
        const done = current > index;
        const running = current === index;
        return (
          <li
            key={name}
            data-substep={name}
            data-state={done ? "done" : running ? "running" : "todo"}
            className={cn("flex items-center gap-1.5", running && "font-[560] text-ink")}
          >
            {done ? (
              <CheckIcon aria-hidden className="size-3 text-accent-text" />
            ) : (
              <StatusDot tone={running ? "accent" : "muted"} hollow={!running} className="mx-[2.5px]" />
            )}
            {ANALYSIS_SUBSTEP_LABELS[name] ?? name}
            {running && <span className="sr-only"> (running)</span>}
          </li>
        );
      })}
    </ol>
  );
}

export function ProcessingPanel({ paper, substep }: { paper: PaperDetail; substep: string | null }) {
  const queue = paper.queue ?? null;
  const canRunNext = queue !== null && (queue.state === "queued" || queue.state === "parked");
  const analyzing = queue?.state === "running" && queue.current_step === "analyze";

  return (
    <div className="text-[0.84375rem] leading-5" data-testid="processing-panel">
      {analyzing && <AnalysisSubstepTrack substep={substep} />}
      <dl>
        <Kv label="Paper">{paperStatusWord(paper.status)}</Kv>
        <Kv label="PDF">{PDF_STATUS_LABELS[paper.pdf_status] ?? paper.pdf_status}</Kv>
        {queue === null ? (
          <Kv label="Queue">Nothing queued: the paper has no pending or running item</Kv>
        ) : (
          <>
            <Kv label="State">
              <span className="inline-flex items-center gap-2">
                <StatusDot tone={STATE_TONES[queue.state]} />
                {STATE_LABELS[queue.state]}
              </span>
            </Kv>
            {queue.current_step != null && (
              <Kv label="Step">
                {runningStepLabel(queue.current_step)}{" "}
                <code className="font-mono text-[0.75rem] text-ink-2">{queue.current_step}</code>
              </Kv>
            )}
            {queue.position != null && <Kv label="Position">#{queue.position} pending</Kv>}
            <Kv label="Priority">{queue.priority}</Kv>
            <Kv label="Depth">{queue.depth}</Kv>
            <Kv label="Kind">{KIND_LABELS[queue.kind]}</Kv>
            {queue.attempts > 0 && <Kv label="Attempts">{queue.attempts}</Kv>}
            <Kv label="Enqueued">{formatLongDate(queue.enqueued_at)}</Kv>
            {queue.started_at != null && (
              <Kv label="Started">
                {formatLongDate(queue.started_at)}
                <span className="text-ink-2"> · {formatRelativeTime(queue.started_at)}</span>
              </Kv>
            )}
            {queue.last_error != null && (
              <Kv label="Last error">
                <span className="text-danger">{queue.last_error}</span>
              </Kv>
            )}
          </>
        )}
      </dl>
      <div className={PANEL_FOOT}>
        <span>
          {queue === null
            ? "Reprocessing goes through the queue, one paper at a time."
            : `${KIND_LABELS[queue.kind]} item`}
        </span>
        <span className="flex-1" />
        {canRunNext && <RunNextButton paperId={paper.id} queue={queue} />}
        {queue?.state === "failed" && <RetryQueueItemButton paperId={paper.id} queue={queue} />}
        <ReprocessMenu paperId={paper.id} />
      </div>
    </div>
  );
}
