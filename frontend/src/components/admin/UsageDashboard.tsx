/**
 * LLM usage (`GET /admin/usage?group_by=task|model|day&from=&to=` — design §12), the LLM section
 * of Activity's Usage view: four numbers (calls, input and output tokens, cost), the cost per day
 * as one accent series, and the buckets by task, model or day as a table that scrolls inside its
 * card in a narrow window. Recharts draws on the theme's palette (`chart-palette.ts`), never
 * animated; the table keeps every number accessible (and testable) whatever the chart's size.
 */

import { useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { ADMIN_ROW, ADMIN_TD, ADMIN_TH } from "@/components/admin/admin-styles";
import { AdminQueryError } from "@/components/admin/AdminGate";
import { AdminCard, AdminSection } from "@/components/admin/AdminPage";
import { useChartPalette, type ChartPalette } from "@/components/admin/chart-palette";
import { formatNumber, formatUsd } from "@/components/admin/format";
import { useUsage, type UsageGroupBy, type UsageResponse } from "@/components/admin/use-admin";
import { chartDays, shortDay, type UsageRange } from "@/components/admin/usage-range";
import { SegmentedControl } from "@/components/primitives/segmented-control";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { llmTaskLabel } from "@/components/queue/queue-labels";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

const BREAKDOWNS: { value: UsageGroupBy; label: string }[] = [
  { value: "task", label: "By task" },
  { value: "model", label: "By model" },
  { value: "day", label: "By day" },
];

const KEY_HEADER: Record<UsageGroupBy, string> = { task: "Task", model: "Model", day: "Day" };

type Bucket = UsageResponse["buckets"][number];

interface CostDatum {
  key: string;
  cost: number;
}

const compactNumber = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

/** One of the four numbers: the value over its label. */
function UsageNumber({ label, value, testId }: { label: string; value: string; testId?: string }) {
  return (
    <div className="flex min-w-0 flex-col-reverse gap-0.5">
      <dt className="truncate text-xs text-ink-2">{label}</dt>
      <dd data-testid={testId} className="text-lg leading-6 font-semibold text-ink tabular-nums">
        {value}
      </dd>
    </div>
  );
}

/** The cost of every day of the range as vertical bars (one accent series). */
function CostPerDayChart({ data, palette }: { data: readonly CostDatum[]; palette: ChartPalette }) {
  const axisTick = { fill: palette.ink2, fontSize: 11, fontFamily: palette.fontSans };
  return (
    <div className="h-48 w-full">
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={[...data]} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid vertical={false} stroke={palette.line} />
          <XAxis
            dataKey="key"
            tick={axisTick}
            tickLine={false}
            axisLine={{ stroke: palette.line }}
            tickFormatter={(value: string) => shortDay(value)}
            minTickGap={16}
          />
          <YAxis
            tick={axisTick}
            tickLine={false}
            axisLine={false}
            width={44}
            tickFormatter={(value: number) => `$${compactNumber.format(value)}`}
          />
          <Tooltip
            cursor={{ fill: palette.hover }}
            isAnimationActive={false}
            formatter={(value) => [formatUsd(Number(value)), "Cost"]}
            labelFormatter={(label) => shortDay(String(label))}
            contentStyle={{
              background: palette.popover,
              border: `1px solid ${palette.line}`,
              borderRadius: 10,
              fontSize: 12,
              fontFamily: palette.fontSans,
              color: palette.ink,
            }}
            labelStyle={{ color: palette.ink2, marginBottom: 2 }}
            itemStyle={{ color: palette.ink }}
          />
          <Bar dataKey="cost" fill={palette.accent} radius={[3, 3, 0, 0]} maxBarSize={24} isAnimationActive={false} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

/** The buckets of one grouping: calls, tokens and cost per task, model or day. */
function BucketsTable({ groupBy, buckets, palette }: { groupBy: UsageGroupBy; buckets: readonly Bucket[]; palette: ChartPalette }) {
  return (
    <Table className="min-w-[36rem]" aria-label={`LLM usage by ${KEY_HEADER[groupBy].toLowerCase()}`}>
      <TableHeader>
        <TableRow className="border-line hover:bg-transparent">
          <TableHead className={ADMIN_TH}>{KEY_HEADER[groupBy]}</TableHead>
          <TableHead className={`${ADMIN_TH} text-right`}>Calls</TableHead>
          <TableHead className={`${ADMIN_TH} text-right`}>Input tokens</TableHead>
          <TableHead className={`${ADMIN_TH} text-right`}>Output tokens</TableHead>
          <TableHead className={`${ADMIN_TH} text-right`}>Cost</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {buckets.map((bucket, index) => (
          <TableRow key={bucket.key} className={ADMIN_ROW}>
            <TableCell className={`${ADMIN_TD} font-mono text-xs`}>
              <span className="flex items-center gap-2">
                {groupBy !== "day" && (
                  <span
                    aria-hidden
                    className="size-[7px] shrink-0 rounded-full"
                    style={{ backgroundColor: palette.series[index % palette.series.length] }}
                  />
                )}
                {groupBy === "task" ? llmTaskLabel(bucket.key) : bucket.key}
              </span>
            </TableCell>
            <TableCell className={`${ADMIN_TD} text-right tabular-nums`}>{formatNumber(bucket.calls)}</TableCell>
            <TableCell className={`${ADMIN_TD} text-right tabular-nums`}>{formatNumber(bucket.input_tokens)}</TableCell>
            <TableCell className={`${ADMIN_TD} text-right tabular-nums`}>{formatNumber(bucket.output_tokens)}</TableCell>
            <TableCell className={`${ADMIN_TD} text-right tabular-nums`}>{formatUsd(bucket.cost_usd)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

/** Placeholders in the final layout (chart card, then the breakdown's rows). */
function LlmSkeleton() {
  return (
    <div role="status" aria-label="Loading LLM usage" className="flex flex-col gap-7 motion-safe:animate-pulse">
      <div className="h-[15rem] rounded-lg bg-surface shadow-sm" />
      <div className="flex flex-col gap-3 rounded-lg bg-surface px-5 py-4 shadow-sm">
        {[0, 1, 2, 3].map((index) => (
          <SkeletonBlock key={index} className="h-3.5 w-full" />
        ))}
      </div>
    </div>
  );
}

/**
 * The LLM section of the Usage view for one (valid) date range. `rangePhrase` completes the
 * empty state: "No LLM calls in the last 7 days".
 */
export function LlmUsageSection({ range, rangePhrase }: { range: UsageRange; rangePhrase: string }) {
  const [groupBy, setGroupBy] = useState<UsageGroupBy>("task");
  const query = { from: range.from, to: range.to };
  // The day buckets feed the numbers and the chart; the breakdown is a second query (the same
  // cache entry when it is by day).
  const perDay = useUsage({ group_by: "day", ...query });
  const breakdown = useUsage({ group_by: groupBy, ...query });
  const palette = useChartPalette();

  const totals = perDay.data?.totals;
  const dayBuckets = perDay.data?.buckets ?? [];
  const costByDay = new Map(dayBuckets.map((bucket) => [bucket.key, bucket.cost_usd ?? 0]));
  const costData: CostDatum[] = chartDays(range, [...costByDay.keys()]).map((day) => ({
    key: day,
    cost: costByDay.get(day) ?? 0,
  }));

  return (
    <div className="flex min-w-0 flex-col gap-6">
      <dl aria-label="LLM totals" className="grid grid-cols-2 gap-x-6 gap-y-4 px-1 sm:grid-cols-4">
        <UsageNumber label="calls" value={formatNumber(totals?.calls)} testId="usage-total-calls" />
        <UsageNumber label="input tokens" value={formatNumber(totals?.input_tokens)} />
        <UsageNumber label="output tokens" value={formatNumber(totals?.output_tokens)} />
        <UsageNumber label="cost" value={formatUsd(totals?.cost_usd)} />
      </dl>

      {perDay.isPending ? (
        <LlmSkeleton />
      ) : perDay.isError ? (
        <AdminQueryError error={perDay.error} />
      ) : dayBuckets.length === 0 ? (
        <AdminCard className="flex flex-col gap-1 px-5 py-6">
          <p className="text-[0.875rem] font-[560] text-ink">No LLM calls {rangePhrase}</p>
          <p className="text-[0.8125rem] leading-[19px] text-ink-2">
            Calls, tokens and cost appear here as papers are analyzed and labelled, and as review pages are
            written.
          </p>
        </AdminCard>
      ) : (
        <>
          <AdminSection label="Cost per day">
            <AdminCard className="px-4 pt-4 pb-3">
              <div role="img" aria-label="Cost per day, bar chart; the table below lists the numbers by day">
                <CostPerDayChart data={costData} palette={palette} />
              </div>
            </AdminCard>
          </AdminSection>
          <AdminSection
            label="Breakdown"
            aside={
              <SegmentedControl aria-label="Group LLM usage" value={groupBy} onValueChange={setGroupBy} options={BREAKDOWNS} />
            }
          >
            <AdminCard>
              {breakdown.isPending ? (
                <div role="status" aria-label="Loading the breakdown" className="flex flex-col gap-3 px-5 py-4 motion-safe:animate-pulse">
                  {[0, 1, 2].map((index) => (
                    <SkeletonBlock key={index} className="h-3.5 w-full" />
                  ))}
                </div>
              ) : breakdown.isError ? (
                <p role="alert" className="px-5 py-4 text-[0.8125rem] text-danger">
                  {breakdown.error instanceof Error ? breakdown.error.message : "Could not load the breakdown."}
                </p>
              ) : (
                <BucketsTable groupBy={groupBy} buckets={breakdown.data.buckets} palette={palette} />
              )}
            </AdminCard>
          </AdminSection>
        </>
      )}
    </div>
  );
}
