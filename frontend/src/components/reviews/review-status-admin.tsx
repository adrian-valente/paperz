/**
 * Admin: the review build status (`GET /api/v1/reviews/status`: last run with cost, labels
 * pending an update, last run's cost — design §6.8, sprint-3 objective 8), as four quiet numbers
 * (slide 10's style). Since R2 there is no schedule form: review pages are built only when the
 * user asks on the label page, so there is no nightly hour/timezone to configure and no next run.
 */

import { AdminCard, AdminSection } from "@/components/admin/AdminPage";
import { formatDateTime, formatUsd } from "@/components/admin/format";
import { SMALL_BUTTON } from "@/components/papers/paper-ui";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { Button } from "@/components/ui/button";
import { formatWhen } from "@/components/reviews/review-time";
import { useReviewStatus } from "@/components/reviews/use-reviews";

export function ReviewStatusAdmin() {
  const status = useReviewStatus();
  return (
    <AdminSection label="Review builds">
      {status.isPending ? (
        <AdminCard className="px-5 py-4">
          <div
            role="status"
            aria-label="Loading the review status"
            className="grid grid-cols-2 gap-4 py-1 motion-safe:animate-pulse @min-[34rem]/admin:grid-cols-4"
          >
            {[0, 1, 2, 3].map((index) => (
              <div key={index} className="flex flex-col gap-2">
                <SkeletonBlock className="h-5 w-14" />
                <SkeletonBlock className="h-3 w-24" />
              </div>
            ))}
          </div>
        </AdminCard>
      ) : status.isError ? (
        <div role="alert" className="flex flex-wrap items-center gap-3 rounded-lg bg-danger-soft px-4 py-3 text-[0.8125rem] text-danger">
          <span>
            <span className="font-semibold">Could not load the review status.</span>{" "}
            {status.error instanceof Error ? status.error.message : "Unexpected error."}
          </span>
          <Button type="button" variant="outline" className={`${SMALL_BUTTON} ml-auto`} onClick={() => void status.refetch()}>
            Try again
          </Button>
        </div>
      ) : (
        <AdminCard className="px-5 py-4">
          <ReviewStatusCard status={status.data} />
        </AdminCard>
      )}
    </AdminSection>
  );
}

function Stat({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col-reverse gap-0.5">
      <dt className="text-xs text-ink-2">{label}</dt>
      <dd className="min-w-0 text-lg leading-6 font-semibold text-ink tabular-nums">{children}</dd>
    </div>
  );
}

/** The four numbers: labels pending, last run, built / failed, last run cost. Pages are built on demand only. */
export function ReviewStatusCard({ status }: { status: ReturnType<typeof useReviewStatus>["data"] }) {
  if (status == null) return null;
  const lastRun = status.last_run;
  return (
    <dl className="grid grid-cols-2 gap-x-6 gap-y-4 py-1 @min-[34rem]/admin:grid-cols-4">
      <Stat label="Labels pending">{status.labels_pending}</Stat>
      <Stat label="Last run">
        {lastRun == null ? (
          "—"
        ) : (
          <span className="flex flex-col">
            <span
              className="truncate text-[0.875rem] leading-6"
              title={lastRun.finished_at != null ? `Finished ${formatDateTime(lastRun.finished_at)}` : "Still running"}
            >
              {formatWhen(lastRun.started_at)}
            </span>
          </span>
        )}
      </Stat>
      <Stat label="Built · failed">
        {lastRun == null ? (
          "—"
        ) : (
          <>
            {lastRun.labels_built}
            <span className="text-ink-3"> · </span>
            <span className={lastRun.labels_failed > 0 ? "text-danger" : undefined}>{lastRun.labels_failed}</span>
            <span className="ml-2 inline-flex h-5 items-center rounded-xs bg-surface-2 px-1.5 align-[3px] text-[0.6875rem] font-semibold text-ink-2">
              {lastRun.trigger}
            </span>
          </>
        )}
      </Stat>
      <Stat label="Last run cost">{formatUsd(status.last_run_cost_usd ?? lastRun?.cost_usd)}</Stat>
      <div className="col-span-full">
        <dt className="sr-only">Builds</dt>
        <dd className="text-[0.8125rem] text-ink-2">
          Review pages are built only on request (Write review or Update now on a label&apos;s page) — there is no
          scheduled run.
          {lastRun?.error != null && lastRun.error !== "" && (
            <span className="mt-1 block text-danger">Last run error: {lastRun.error}</span>
          )}
        </dd>
      </div>
    </dl>
  );
}
