/**
 * Activity's Usage view (`/queue?view=usage`, admins only; sprint 5 S2): what the pipeline used,
 * for a range of UTC days (last 7 days, last 30 days, or custom with the From / to day inputs of
 * the former usage page). Two calm sections in the 700 px column:
 *
 * - **LLM** (`GET /admin/usage`): four numbers, the cost per day, the breakdown by task, model
 *   or day (`LlmUsageSection`);
 * - **External APIs** (`GET /usage/sources`): one row per source with requests, cache share,
 *   errors and rate limits (amber when non-zero), mean latency, a per-day sparkline and the
 *   breaker state (`SourceUsageTable`).
 *
 * Loaded lazily by the Activity page, so its chart library stays out of the initial bundle.
 */

import { useId, useState, type ReactNode } from "react";

import { AdminQueryError } from "@/components/admin/AdminGate";
import { AdminCard } from "@/components/admin/AdminPage";
import { LlmUsageSection } from "@/components/admin/UsageDashboard";
import {
  chartDays,
  isEmptyRange,
  presetRange,
  rangePhrase,
  resolveRange,
  USAGE_RANGE_PRESETS,
  type UsageRange,
  type UsageRangePreset,
} from "@/components/admin/usage-range";
import { SegmentedControl } from "@/components/primitives/segmented-control";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { SourceUsageTable } from "@/components/queue/SourceUsageTable";
import { useSourceUsage, type SourceUsageResponse } from "@/components/queue/usage-api";
import { formatCount, formatShare } from "@/components/queue/usage-format";
import { useNow } from "@/components/queue/use-now";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

function UsageSection({ title, hint, children }: { title: string; hint?: ReactNode; children: ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="flex min-w-0 flex-col gap-4">
      <div className="flex min-h-6 flex-wrap items-baseline gap-x-2.5 gap-y-1 border-b border-line pb-2.5">
        <h2 id={id} className="text-[0.9375rem] font-semibold text-ink">
          {title}
        </h2>
        {hint != null && <span className="text-[0.8125rem] text-ink-2">{hint}</span>}
      </div>
      {children}
    </section>
  );
}

function RangeControls({
  preset,
  custom,
  onPresetChange,
  onCustomChange,
}: {
  preset: UsageRangePreset;
  custom: UsageRange;
  onPresetChange: (preset: UsageRangePreset) => void;
  onCustomChange: (range: UsageRange) => void;
}) {
  return (
    <div className="flex min-h-8 flex-wrap items-center gap-x-5 gap-y-3">
      <SegmentedControl aria-label="Date range" value={preset} onValueChange={onPresetChange} options={USAGE_RANGE_PRESETS} />
      {preset === "custom" && (
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-2">
          <div className="flex items-center gap-2">
            <Label htmlFor="usage-from" className="text-xs font-normal text-ink-2">
              From<span className="sr-only"> (inclusive)</span>
            </Label>
            <Input
              id="usage-from"
              type="date"
              title="From this UTC day (inclusive)"
              className="h-8 w-[9.5rem] text-[0.8125rem] md:text-[0.8125rem]"
              value={custom.from ?? ""}
              onChange={(event) => onCustomChange({ ...custom, from: event.target.value === "" ? null : event.target.value })}
            />
          </div>
          <div className="flex items-center gap-2">
            <Label htmlFor="usage-to" className="text-xs font-normal text-ink-2">
              to<span className="sr-only"> (exclusive)</span>
            </Label>
            <Input
              id="usage-to"
              type="date"
              title="Up to this UTC day (exclusive)"
              className="h-8 w-[9.5rem] text-[0.8125rem] md:text-[0.8125rem]"
              value={custom.to ?? ""}
              onChange={(event) => onCustomChange({ ...custom, to: event.target.value === "" ? null : event.target.value })}
            />
          </div>
        </div>
      )}
    </div>
  );
}

/** Rows in the final layout while the API usage loads. */
function SourcesSkeleton() {
  return (
    <div role="status" aria-label="Loading API usage" className="rounded-lg bg-surface shadow-sm motion-safe:animate-pulse">
      <div className="h-9 border-b border-line" />
      {[0, 1, 2, 3, 4, 5].map((index) => (
        <div key={index} className="flex h-11 items-center gap-6 border-b border-line px-5 last:border-b-0">
          <SkeletonBlock className="h-3 w-28" />
          <SkeletonBlock className="ml-auto h-3 w-64" />
        </div>
      ))}
    </div>
  );
}

/** Whether anything happened at all: requests, cache hits, refused calls or an open breaker. */
function hasAnyUsage(data: SourceUsageResponse): boolean {
  const { totals } = data;
  return (
    totals.requests > 0 ||
    totals.cache_hits > 0 ||
    totals.outcomes.breaker_open > 0 ||
    data.buckets.some((bucket) => bucket.breaker_open_until != null)
  );
}

function ExternalApis({
  range,
  phrase,
  rangeLabel,
  now,
}: {
  range: UsageRange;
  phrase: string;
  rangeLabel: string;
  now: number;
}) {
  const usage = useSourceUsage(range);
  const data = usage.data;
  const hint =
    data === undefined || data.totals.requests + data.totals.cache_hits === 0
      ? "Semantic Scholar, Crossref, arXiv, bioRxiv, PubMed, Unpaywall"
      : `${formatCount(data.totals.requests)} request${data.totals.requests === 1 ? "" : "s"} · ${formatShare(data.totals.cache_hit_rate)} from the cache`;
  const days = data === undefined ? [] : chartDays(range, data.buckets.flatMap((bucket) => (bucket.days ?? []).map((point) => point.day)));

  return (
    <UsageSection title="External APIs" hint={hint}>
      {usage.isPending ? (
        <SourcesSkeleton />
      ) : usage.isError ? (
        <AdminQueryError error={usage.error} />
      ) : !hasAnyUsage(usage.data) ? (
        <AdminCard className="flex flex-col gap-1 px-5 py-6">
          <p className="text-[0.875rem] font-[560] text-ink">No requests to external APIs {phrase}</p>
          <p className="text-[0.8125rem] leading-[19px] text-ink-2">
            Requests to Semantic Scholar, Crossref, arXiv, bioRxiv, PubMed and Unpaywall appear here as papers
            are resolved, explored and their PDFs searched. They are counted from this version on.
          </p>
        </AdminCard>
      ) : (
        <AdminCard>
          <SourceUsageTable buckets={usage.data.buckets} days={days} rangeLabel={rangeLabel} now={now} />
        </AdminCard>
      )}
    </UsageSection>
  );
}

export function UsageView() {
  const now = useNow(60_000);
  const [preset, setPreset] = useState<UsageRangePreset>("30d");
  const [custom, setCustom] = useState<UsageRange>({ from: null, to: null });
  const range = resolveRange(preset, custom, now);
  const phrase = rangePhrase(preset, range);
  const rangeLabel =
    preset === "custom"
      ? phrase.charAt(0).toUpperCase() + phrase.slice(1)
      : (USAGE_RANGE_PRESETS.find((option) => option.value === preset)?.label ?? "");

  const changePreset = (next: UsageRangePreset) => {
    // Custom starts from the range on screen, so the day inputs are filled in.
    if (next === "custom" && preset !== "custom" && custom.from === null && custom.to === null) {
      setCustom(presetRange(preset, now));
    }
    setPreset(next);
  };

  return (
    <div className="flex min-w-0 flex-col gap-9">
      <RangeControls preset={preset} custom={custom} onPresetChange={changePreset} onCustomChange={setCustom} />
      {isEmptyRange(range) ? (
        <p role="alert" className="-mt-5 text-[0.8125rem] text-danger">
          The last day must come after the first: “to” is the day after the range ends.
        </p>
      ) : (
        <>
          <UsageSection title="LLM" hint="calls, tokens and cost">
            <LlmUsageSection range={range} rangePhrase={phrase} />
          </UsageSection>
          <ExternalApis range={range} phrase={phrase} rangeLabel={rangeLabel} now={now} />
        </>
      )}
    </div>
  );
}
