/**
 * External APIs in Activity's Usage view (sprint 5 S2): one row per source with its requests,
 * the share answered from the cache, errors and rate-limited answers (amber when non-zero), the
 * mean latency and a per-day sparkline; a source whose circuit breaker is open says "paused".
 * The source's name opens every outcome and the breaker state in a small card, so the row stays
 * calm and nothing is more than one click away. The table scrolls inside its card when narrow.
 */

import { ChevronDown } from "lucide-react";

import { ADMIN_ROW, ADMIN_TD, ADMIN_TH } from "@/components/admin/admin-styles";
import { StatusDot } from "@/components/primitives/status-dot";
import { formatUntil } from "@/components/queue/format";
import { formatFullTime, sourceName } from "@/components/queue/queue-labels";
import { SourceDayBars } from "@/components/queue/SourceDayBars";
import type { SourceUsageBucket } from "@/components/queue/usage-api";
import { formatCount, formatLatency, formatShare, OUTCOME_ROWS } from "@/components/queue/usage-format";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/utils";

const NUMBER_CELL = cn(ADMIN_TD, "px-3 text-right tabular-nums");
const NUMBER_HEAD = cn(ADMIN_TH, "px-3 text-right");

/** A count that is a problem when non-zero (errors, rate-limited): amber then. */
function ProblemCount({ value }: { value: number }) {
  return <span className={value > 0 ? "font-[560] text-amber-ink" : "text-ink-2"}>{formatCount(value)}</span>;
}

function BreakerLine({ until, now }: { until: string | null | undefined; now: number }) {
  if (until == null) return <span className="text-ink">Closed</span>;
  return (
    <span className="text-amber-ink" title={`Open until ${formatFullTime(until)}`}>
      Open, retries {formatUntil(until, now)}
    </span>
  );
}

/** The source's name; opens every outcome of the range and the breaker state. */
function SourceDetails({ bucket, rangeLabel, now }: { bucket: SourceUsageBucket; rangeLabel: string; now: number }) {
  const name = sourceName(bucket.key);
  const paused = bucket.breaker_open_until != null;
  return (
    <Popover>
      <PopoverTrigger
        className="-mx-1.5 flex items-center gap-1.5 rounded-sm px-1.5 py-1 text-left text-[0.8125rem] font-[560] text-ink outline-none transition-colors duration-(--duration-fast) hover:bg-ink/[0.045] focus-visible:ring-2 focus-visible:ring-ring/50 data-[state=open]:bg-ink/[0.045]"
      >
        <span>{name}</span>
        {paused && " "}
        {paused && (
          <span className="flex shrink-0 items-center gap-1 text-xs font-normal text-amber-ink">
            <StatusDot tone="amber" />
            paused
          </span>
        )}
        <ChevronDown aria-hidden className="size-3 shrink-0 text-ink-2" />
      </PopoverTrigger>
      <PopoverContent align="start" className="flex w-72 flex-col gap-3 rounded-lg p-4">
        <div className="flex items-baseline justify-between gap-3">
          <p className="text-[0.875rem] font-[560] text-ink">{name}</p>
          <p className="text-xs text-ink-2">{rangeLabel}</p>
        </div>
        <dl aria-label={`${name}: outcomes`} className="flex flex-col">
          {OUTCOME_ROWS.map(({ key, label, problem }) => {
            const value = bucket.outcomes[key] ?? 0;
            return (
              <div key={key} className="flex h-7 items-center justify-between gap-6 text-[0.8125rem]">
                <dt className="text-ink-2">{label}</dt>
                <dd className={cn("tabular-nums", problem && value > 0 ? "font-[560] text-amber-ink" : "text-ink")}>
                  {formatCount(value)}
                </dd>
              </div>
            );
          })}
        </dl>
        <dl className="flex flex-col border-t border-line pt-2">
          <div className="flex h-7 items-center justify-between gap-6 text-[0.8125rem]">
            <dt className="text-ink-2">Mean latency</dt>
            <dd className="text-ink tabular-nums">{formatLatency(bucket.mean_latency_ms)}</dd>
          </div>
          <div className="flex h-7 items-center justify-between gap-6 text-[0.8125rem]">
            <dt className="text-ink-2">Circuit breaker</dt>
            <dd>
              <BreakerLine until={bucket.breaker_open_until} now={now} />
            </dd>
          </div>
        </dl>
      </PopoverContent>
    </Popover>
  );
}

export function SourceUsageTable({
  buckets,
  days,
  rangeLabel,
  now,
}: {
  buckets: readonly SourceUsageBucket[];
  /** Every day of the range, oldest first (the sparklines' axis). */
  days: readonly string[];
  /** The range in a few words for the details card: "Last 7 days". */
  rangeLabel: string;
  now: number;
}) {
  return (
    <Table className="min-w-[40rem]" aria-label="External API usage by source">
      <TableHeader>
        <TableRow className="border-line hover:bg-transparent">
          <TableHead className={ADMIN_TH}>Source</TableHead>
          <TableHead className={NUMBER_HEAD}>Requests</TableHead>
          <TableHead className={NUMBER_HEAD} title="Share of the calls answered from the cache">
            Cached
          </TableHead>
          <TableHead className={NUMBER_HEAD} title="4xx (other than 404 and 429), 5xx and network errors">
            Errors
          </TableHead>
          <TableHead className={NUMBER_HEAD} title="429 answers">
            Rate-limited
          </TableHead>
          <TableHead className={NUMBER_HEAD} title="Mean time of the requests that reached the source">
            Latency
          </TableHead>
          <TableHead className={cn(ADMIN_TH, "text-right")}>Per day</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {buckets.map((bucket) => (
          <TableRow key={bucket.key} className={ADMIN_ROW}>
            <TableCell className={cn(ADMIN_TD, "py-0 whitespace-nowrap")}>
              <SourceDetails bucket={bucket} rangeLabel={rangeLabel} now={now} />
            </TableCell>
            <TableCell className={NUMBER_CELL}>{formatCount(bucket.requests)}</TableCell>
            <TableCell className={NUMBER_CELL}>{formatShare(bucket.cache_hit_rate)}</TableCell>
            <TableCell className={NUMBER_CELL}>
              <ProblemCount value={bucket.errors} />
            </TableCell>
            <TableCell className={NUMBER_CELL}>
              <ProblemCount value={bucket.rate_limited} />
            </TableCell>
            <TableCell className={NUMBER_CELL}>{formatLatency(bucket.mean_latency_ms)}</TableCell>
            <TableCell className={cn(ADMIN_TD, "py-0")}>
              <div className="flex justify-end">
                <SourceDayBars days={days} points={bucket.days ?? []} source={sourceName(bucket.key)} />
              </div>
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
