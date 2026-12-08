/**
 * The label page's quiet status line (A4 on the review page): one line under the action row while
 * a review build runs ("Rebuilding review · writing, step 2 of 3"), or after it failed (the error
 * and Retry) or was skipped (Dismiss). Otherwise the line is empty: its 20 px slot is always
 * reserved, so a build starting or ending never moves the article.
 */

import { CircleAlertIcon } from "lucide-react";

import { LINK } from "@/components/papers/paper-ui";
import { ProgressRing } from "@/components/papers/paper-status-line";
import {
  BUILD_STEP_COUNT,
  BUILD_STEPS,
  clearReviewBuild,
  type ReviewBuild,
} from "@/components/reviews/review-build-store";
import { useReviewStatus } from "@/components/reviews/use-reviews";
import { LiveRing } from "@/routes/library/paper-row";
import { cn } from "@/lib/utils";

const BUILD_VERB: Record<ReviewBuild["kind"], string> = {
  write: "Writing the review",
  update: "Updating the review",
  rebuild: "Rebuilding the review",
};

/** The run's error text, from the review status (its last run is this build's run). */
function useRunError(build: ReviewBuild | null): string | null {
  const failed = build?.phase === "failed";
  const status = useReviewStatus({ enabled: failed });
  const run = status.data?.last_run;
  if (!failed || run == null || run.id !== build.runId) return null;
  return run.error ?? null;
}

export function ReviewStatusLine({
  build,
  onRetry,
}: {
  build: ReviewBuild | null;
  /** Opens the build dialog again (a retry also shows the estimate first). */
  onRetry: () => void;
}) {
  const error = useRunError(build);
  const base = "mt-2.5 flex h-5 min-w-0 items-center gap-2.5 text-[0.8125rem] whitespace-nowrap text-ink-2";
  if (build === null) return <div aria-hidden className={base} data-testid="review-status-line" />;

  if (build.phase === "failed" || build.phase === "skipped") {
    const failed = build.phase === "failed";
    return (
      <div role={failed ? "alert" : "status"} className={base} data-testid="review-status-line">
        {failed ? (
          <CircleAlertIcon aria-hidden className="size-3.5 shrink-0 text-danger" />
        ) : (
          <span aria-hidden className="size-[7px] shrink-0 rounded-full bg-ink-3" />
        )}
        <span className={cn("min-w-0 truncate", failed && "text-danger")} title={error ?? undefined}>
          {failed ? (
            <>
              <span className="font-[560]">The review build failed</span>
              {error !== null ? `: ${error}` : ". Nothing was changed."}
            </>
          ) : (
            "Build skipped: nothing new to write, or the review was edited meanwhile."
          )}
        </span>
        {failed && (
          <button type="button" className={cn(LINK, "shrink-0 font-[560]")} onClick={onRetry}>
            Retry
          </button>
        )}
        <button
          type="button"
          className="shrink-0 text-ink-2 underline-offset-2 outline-none hover:text-ink hover:underline focus-visible:underline"
          onClick={() => clearReviewBuild(build.labelId)}
        >
          Dismiss
        </button>
      </div>
    );
  }

  const step = BUILD_STEPS[build.phase];
  return (
    <div role="status" className={base} data-testid="review-status-line">
      {build.phase === "queued" ? (
        <LiveRing still className="size-3.5 text-ink-2" />
      ) : (
        <ProgressRing value={(step.index - 0.5) / BUILD_STEP_COUNT} className="motion-safe:animate-pulse" />
      )}
      <span className="min-w-0 truncate">
        <span className="font-[560] text-ink">{BUILD_VERB[build.kind]}</span>
        {` · ${step.noun}, step ${step.index} of ${BUILD_STEP_COUNT}`}
      </span>
    </div>
  );
}
