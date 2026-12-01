/**
 * Admin: the nightly review schedule form (`PUT /api/v1/reviews/schedule`) and the review status
 * (`GET /api/v1/reviews/status`: last/next run, labels pending, last run's cost — design §6.8,
 * sprint-3 objective 8). The form validates hour (whole 0–23) and timezone (from the IANA list)
 * client-side before saving; the setting is read by the worker's periodic tick, so changes
 * apply without a restart.
 */

import { useState } from "react";

import { formatDateTime, formatUsd } from "@/components/admin/format";
import { Field } from "@/components/admin/fields";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { timezones } from "@/components/reviews/timezones";
import { usePutReviewSchedule, useReviewStatus, type ReviewSchedule } from "@/components/reviews/use-reviews";

export function ReviewScheduleAdmin() {
  const status = useReviewStatus();
  return (
    <Card>
      <CardHeader>
        <CardTitle>Review schedule</CardTitle>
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
          <div className="flex flex-col gap-6 lg:flex-row lg:items-start lg:gap-10">
            {/* Keyed by the server values: when they change (another admin, an SSE refresh) the
                form remounts instead of clobbering an in-progress edit. */}
            <ReviewScheduleForm
              key={`${status.data.schedule.enabled}:${status.data.schedule.hour}:${status.data.schedule.timezone}`}
              schedule={status.data.schedule}
            />
            <ReviewStatusCard status={status.data} />
          </div>
        )}
      </CardContent>
    </Card>
  );
}

/** The schedule form: enabled, hour (0–23), timezone. Saves with `PUT /reviews/schedule`. */
export function ReviewScheduleForm({ schedule }: { schedule: ReviewSchedule }) {
  const save = usePutReviewSchedule();
  const [enabled, setEnabled] = useState(schedule.enabled);
  const [hour, setHour] = useState(String(schedule.hour));
  const [timezone, setTimezone] = useState(schedule.timezone);
  const [saved, setSaved] = useState(false);

  // `Number`, not `parseInt`: the number input keeps "3.5"/"3e1" in the field and parseInt would
  // silently truncate them to 3 — anything that is not a whole number 0–23 is rejected.
  const hourNumber = Number(hour);
  const hourValid = hour.trim() !== "" && Number.isInteger(hourNumber) && hourNumber >= 0 && hourNumber <= 23;
  const dirty = enabled !== schedule.enabled || hourNumber !== schedule.hour || timezone !== schedule.timezone;

  const onSubmit = () => {
    if (!hourValid) return;
    save.mutate(
      { enabled, hour: hourNumber, timezone },
      { onSuccess: () => setSaved(true) },
    );
  };

  return (
    <form
      className="flex w-full max-w-sm flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit();
      }}
    >
      <div className="flex items-center gap-2">
        <input
          id="schedule-enabled"
          type="checkbox"
          className="size-4 accent-primary"
          checked={enabled}
          onChange={(event) => {
            setEnabled(event.target.checked);
            setSaved(false);
          }}
        />
        <Label htmlFor="schedule-enabled">Nightly review build enabled</Label>
      </div>
      <Field
        label="Hour (local time, 0–23)"
        htmlFor="schedule-hour"
        hint="The build runs at most once per local calendar day, at or after this hour."
      >
        <Input
          id="schedule-hour"
          type="number"
          min={0}
          max={23}
          step={1}
          value={hour}
          onChange={(event) => {
            setHour(event.target.value);
            setSaved(false);
          }}
          aria-invalid={!hourValid}
        />
      </Field>
      {!hourValid && (
        <p role="alert" className="text-sm text-destructive">
          The hour must be a whole number between 0 and 23.
        </p>
      )}
      <Field label="Timezone" htmlFor="schedule-timezone">
        <Select
          value={timezone}
          onValueChange={(value) => {
            setTimezone(value);
            setSaved(false);
          }}
        >
          <SelectTrigger id="schedule-timezone" className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {timezones().map((tz) => (
              <SelectItem key={tz} value={tz}>
                {tz}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </Field>
      {save.isError && (
        <p role="alert" className="text-sm text-destructive">
          {save.error instanceof Error ? save.error.message : "Could not save the schedule."}
        </p>
      )}
      {saved && !save.isError && (
        <p className="text-sm text-green-700 dark:text-green-400">Schedule saved.</p>
      )}
      <div>
        <Button type="submit" disabled={!hourValid || !dirty || save.isPending}>
          {save.isPending ? "Saving…" : "Save schedule"}
        </Button>
      </div>
    </form>
  );
}

/** The status card: schedule summary, last/next run, labels pending, last run's cost. */
export function ReviewStatusCard({ status }: { status: ReturnType<typeof useReviewStatus>["data"] }) {
  if (status == null) return null;
  const lastRun = status.last_run;
  return (
    <dl className="grid w-full max-w-md grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm">
      <dt className="text-muted-foreground">Schedule</dt>
      <dd>
        {status.schedule.enabled
          ? `nightly at ${String(status.schedule.hour).padStart(2, "0")}:00 ${status.schedule.timezone}`
          : "disabled"}
      </dd>
      <dt className="text-muted-foreground">Labels pending</dt>
      <dd>
        <Badge variant={status.labels_pending > 0 ? "default" : "secondary"}>
          {status.labels_pending}
        </Badge>
      </dd>
      <dt className="text-muted-foreground">Next run</dt>
      <dd>{formatDateTime(status.next_run_at)}</dd>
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
