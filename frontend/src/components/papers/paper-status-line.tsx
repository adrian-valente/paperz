/**
 * The quiet status line of the paper header (A4, slides 04 and 13): one line at the right of the
 * header's fixed-height eyebrow row (so it appears and disappears without shifting the page),
 * shown only while something runs or waits ("Analyzing · summary, step 2 of 7", "Queued ·
 * position 3", "Waiting for a PDF", an upload in flight) or failed (the error and Retry). When the
 * paper is ready and nothing is queued there is no line at all. The failed line ("Failed · … ·
 * Retry") also offers Delete, which opens the delete-paper confirm dialog (the common case is a
 * failed add). It truncates rather than wraps, and links to Activity for the whole queue. Updates
 * live (the detail refetches on queue events, the analyze sub-step comes from `usePaperLive`).
 */

import type { ReactNode } from "react";
import { Link } from "@tanstack/react-router";
import { ChevronRightIcon, CircleAlertIcon, ClockIcon } from "lucide-react";

import {
  ANALYSIS_SUBSTEPS,
  ANALYSIS_SUBSTEP_OBJECTS,
  PIPELINE_STEPS,
  analysisSubstepIndex,
  runningStepLabel,
} from "@/components/papers/analysis";
import { LINK } from "@/components/papers/paper-ui";
import { RetryQueueItemButton, RunNextButton } from "@/components/papers/queue-status";
import type { PaperDetail } from "@/components/papers/use-papers";
import { cn } from "@/lib/utils";

/** A static 14 px progress ring (`rr-ring`): the share of the work already done. */
export function ProgressRing({ value, className }: { value: number; className?: string }) {
  const radius = 5.5;
  const circumference = 2 * Math.PI * radius;
  const done = Math.min(1, Math.max(0.06, value));
  return (
    <svg viewBox="0 0 14 14" aria-hidden className={cn("size-3.5 shrink-0 -rotate-90", className)}>
      <circle cx="7" cy="7" r={radius} fill="none" stroke="var(--color-line-strong)" strokeWidth="2" />
      <circle
        cx="7"
        cy="7"
        r={radius}
        fill="none"
        stroke="var(--color-accent-text)"
        strokeWidth="2"
        strokeLinecap="round"
        strokeDasharray={`${done * circumference} ${circumference}`}
      />
    </svg>
  );
}

export interface PaperLocalActivity {
  /** A PDF upload started from this page. */
  upload: { pending: boolean; fileName: string | null; error: string | null; dismiss: () => void };
  /** The last reprocess request from this page failed (e.g. 409, an item is already open). */
  reprocess: { error: string | null; dismiss: () => void; retryAnalysis: () => void };
}

interface Line {
  tone: "running" | "waiting" | "failed";
  icon: ReactNode;
  title: string;
  detail?: ReactNode;
  actions?: ReactNode;
}

function Sep() {
  return (
    <span aria-hidden className="text-ink-3">
      ·
    </span>
  );
}

function ActivityLink() {
  return (
    <Link to="/queue" className={cn(LINK, "inline-flex shrink-0 items-center")}>
      Activity
      <ChevronRightIcon aria-hidden className="size-3" />
    </Link>
  );
}

function DismissButton({ onClick }: { onClick: () => void }) {
  return (
    <button type="button" className={LINK} onClick={onClick}>
      Dismiss
    </button>
  );
}

function computeLine(
  paper: PaperDetail,
  substep: string | null,
  local: PaperLocalActivity,
  onPickPdf: () => void,
  onDelete: (() => void) | undefined,
): Line | null {
  const failedIcon = <CircleAlertIcon aria-hidden className="size-3.5 shrink-0 text-danger" />;
  if (local.upload.pending) {
    return {
      tone: "running",
      icon: <ProgressRing value={0.5} />,
      title: "Uploading PDF",
      detail: local.upload.fileName ?? undefined,
    };
  }
  if (local.upload.error !== null) {
    return {
      tone: "failed",
      icon: failedIcon,
      title: "Upload failed",
      detail: local.upload.error,
      actions: <DismissButton onClick={local.upload.dismiss} />,
    };
  }
  if (local.reprocess.error !== null) {
    return {
      tone: "failed",
      icon: failedIcon,
      title: "Could not reprocess",
      detail: local.reprocess.error,
      actions: <DismissButton onClick={local.reprocess.dismiss} />,
    };
  }

  const queue = paper.queue ?? null;
  if (queue === null) {
    if (paper.analysis_status === "failed") {
      return {
        tone: "failed",
        icon: failedIcon,
        title: "Analysis failed",
        detail: "the last run did not finish",
        actions: (
          <button type="button" className={LINK} onClick={local.reprocess.retryAnalysis}>
            Retry
          </button>
        ),
      };
    }
    return null;
  }

  switch (queue.state) {
    case "running": {
      const step = queue.current_step ?? null;
      if (step === "analyze") {
        const index = substep === null ? -1 : analysisSubstepIndex(substep);
        const total = ANALYSIS_SUBSTEPS.length;
        return {
          tone: "running",
          icon: <ProgressRing value={index < 0 ? 0 : index / total} />,
          title: runningStepLabel(step),
          detail:
            index < 0
              ? undefined
              : `${ANALYSIS_SUBSTEP_OBJECTS[substep ?? ""] ?? substep}, step ${index + 1} of ${total}`,
          actions: <ActivityLink />,
        };
      }
      const index = PIPELINE_STEPS.findIndex((entry) => entry.step === step);
      return {
        tone: "running",
        icon: <ProgressRing value={index < 0 ? 0 : index / PIPELINE_STEPS.length} />,
        title: runningStepLabel(step),
        detail: index < 0 ? undefined : `step ${index + 1} of ${PIPELINE_STEPS.length}`,
        actions: <ActivityLink />,
      };
    }
    case "queued":
      return {
        tone: "waiting",
        icon: <ClockIcon aria-hidden className="size-3.5 shrink-0 text-ink-2" />,
        title: "Queued",
        detail:
          queue.position != null
            ? `position ${queue.position}`
            : "not claimable right now (paused or retrying later)",
        actions: (
          <>
            <RunNextButton paperId={paper.id} queue={queue} variant="link" />
            <Sep />
            <ActivityLink />
          </>
        ),
      };
    case "parked":
      return {
        tone: "waiting",
        icon: <ClockIcon aria-hidden className="size-3.5 shrink-0 text-amber" />,
        title: "Waiting for a PDF",
        actions: (
          <button type="button" className={LINK} onClick={onPickPdf}>
            Upload PDF
          </button>
        ),
      };
    case "failed":
      return {
        tone: "failed",
        icon: failedIcon,
        title: "Failed",
        detail: queue.last_error ?? "unknown error",
        actions: (
          <>
            <RetryQueueItemButton paperId={paper.id} queue={queue} variant="link" />
            {onDelete !== undefined && (
              <>
                <Sep />
                <button type="button" className={LINK} onClick={onDelete}>
                  Delete
                </button>
              </>
            )}
          </>
        ),
      };
    default:
      return null;
  }
}

export function PaperStatusLine({
  paper,
  substep,
  local,
  onPickPdf,
  onDelete,
  className,
}: {
  paper: PaperDetail;
  substep: string | null;
  local: PaperLocalActivity;
  onPickPdf: () => void;
  /** Opens the delete-paper confirm dialog (the failure line's Delete action). */
  onDelete?: () => void;
  /** Placement in the caller's row (the header's eyebrow row, so it never shifts the page). */
  className?: string;
}) {
  const line = computeLine(paper, substep, local, onPickPdf, onDelete);
  if (line === null) return null;
  return (
    <div
      role="status"
      data-testid="paper-status-line"
      data-tone={line.tone}
      className={cn(
        "flex h-[18px] min-w-0 items-center gap-2.5 text-[0.8125rem] whitespace-nowrap text-ink-2",
        className,
      )}
    >
      {line.icon}
      <span className={cn("shrink-0 font-[560]", line.tone === "failed" ? "text-danger" : "text-ink")}>
        {line.title}
      </span>
      {line.detail !== undefined && (
        <>
          <Sep />
          <span className="min-w-0 truncate" title={typeof line.detail === "string" ? line.detail : undefined}>
            {line.detail}
          </span>
        </>
      )}
      {line.actions !== undefined && (
        <>
          <Sep />
          <span className="flex shrink-0 items-center gap-2.5">{line.actions}</span>
        </>
      )}
    </div>
  );
}
