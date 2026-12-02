/**
 * Admin: the review status card (`GET /api/v1/reviews/status`: last run with cost, labels
 * pending an update, last run's cost — design §6.8, sprint-3 objective 8). Since R2 there is no
 * schedule form: review pages are built only when the user presses the button on the label page,
 * so there is no nightly hour/timezone to configure and no next run to show.
 */

import { formatDateTime, formatUsd } from "@/components/admin/format";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { useReviewStatus } from "@/components/reviews/use-reviews";

export function ReviewStatusAdmin() {
  const status = useReviewStatus();
  return (
    <Card>
      <CardHeader>
        <CardTitle>Review builds</CardTitle>
      </CardHeader>
      <CardContent>
        {status.isPending ? (
          <Skeleton className="h-40 w-full" />
        ) : status.isError ? (
          <Alert variant="destructive">
            <AlertTitle>Could not load the review status</AlertTitle>
            <AlertDescription>
              {status.error instanceof Error ? status.error.message : "Unexpected error."}
            </AlertDescription>
          </Alert>
        ) : (
          <ReviewStatusCard status={status.data} />
        )}
      </CardContent>
    </Card>
  );
}

/** The status card: labels pending, last run, last run cost. Pages are built on demand only. */
export function ReviewStatusCard({ status }: { status: ReturnType<typeof useReviewStatus>["data"] }) {
  if (status == null) return null;
  const lastRun = status.last_run;
  return (
    <dl className="grid w-full max-w-md grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm">
      <dt className="text-muted-foreground">Builds</dt>
      <dd className="text-muted-foreground">
        Review pages are built only on request (the label page&apos;s button) — there is no scheduled
        run.
      </dd>
      <dt className="text-muted-foreground">Labels pending</dt>
      <dd>
        <Badge variant={status.labels_pending > 0 ? "default" : "secondary"}>
          {status.labels_pending}
        </Badge>
      </dd>
      <dt className="text-muted-foreground">Last run</dt>
      <dd>
        {lastRun == null ? (
          "—"
        ) : (
          <span className="flex flex-wrap items-center gap-2">
            <Badge variant="outline">{lastRun.trigger}</Badge>
            {formatDateTime(lastRun.started_at)}
            {lastRun.finished_at != null && <> → {formatDateTime(lastRun.finished_at)}</>}
            <span className="text-xs text-muted-foreground">
              {lastRun.labels_built} built, {lastRun.labels_failed} failed
            </span>
          </span>
        )}
      </dd>
      <dt className="text-muted-foreground">Last run cost</dt>
      <dd>{formatUsd(status.last_run_cost_usd ?? lastRun?.cost_usd)}</dd>
    </dl>
  );
}
