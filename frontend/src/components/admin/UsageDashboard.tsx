/**
 * LLM usage dashboard (`GET /admin/usage?group_by=task|model|day&from=&to=` — design §12):
 * totals (calls, tokens, cost) plus charts and a table of the buckets for the selected grouping
 * and date range. Recharts renders the charts on the theme's palette (`chart-palette.ts`):
 * horizontal bars, one colour per bucket, by task or model; one accent series by day. The table
 * keeps the numbers accessible (and testable) regardless of chart size, and scrolls inside its
 * card in a narrow window. Sprint 5: four numbers instead of cards, no chart animation.
 */

import { useState, type ReactNode } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Rectangle,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
  type BarShapeProps,
} from "recharts";

import { ADMIN_ROW, ADMIN_TD, ADMIN_TH } from "@/components/admin/admin-styles";
import { AdminCard, AdminSection } from "@/components/admin/AdminPage";
import { useChartPalette, type ChartPalette } from "@/components/admin/chart-palette";
import { formatNumber, formatUsd } from "@/components/admin/format";
import { useUsage, type UsageGroupBy, type UsageResponse } from "@/components/admin/use-admin";
import { SegmentedControl } from "@/components/primitives/segmented-control";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

const GROUPINGS: { value: UsageGroupBy; label: string }[] = [
  { value: "task", label: "By task" },
  { value: "model", label: "By model" },
  { value: "day", label: "By day" },
];

const GROUP_NOUN: Record<UsageGroupBy, string> = { task: "task", model: "model", day: "day" };

type Bucket = UsageResponse["buckets"][number];
interface ChartDatum {
  key: string;
  calls: number;
  cost: number;
}

const compactNumber = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

function shortDay(iso: string): string {
  const date = new Date(`${iso}T00:00:00Z`);
  return Number.isNaN(date.getTime())
    ? iso
    : date.toLocaleDateString(undefined, { day: "numeric", month: "short", timeZone: "UTC" });
}

function truncate(value: string, max: number): string {
  return value.length > max ? `${value.slice(0, max - 1)}…` : value;
}

function Total({ label, value, testId }: { label: string; value: string; testId?: string }) {
  return (
    <div className="flex min-w-0 flex-col-reverse gap-0.5">
      <dt className="truncate text-xs text-ink-2">{label}</dt>
      <dd data-testid={testId} className="text-lg leading-6 font-semibold text-ink tabular-nums">
        {value}
      </dd>
    </div>
  );
}

/** One bar chart: horizontal bars per bucket (task, model), vertical bars over time (day). */
function UsageChart({
  data,
  metric,
  groupBy,
  palette,
}: {
  data: readonly ChartDatum[];
  metric: "calls" | "cost";
  groupBy: UsageGroupBy;
  palette: ChartPalette;
}) {
  const format = metric === "cost" ? (value: number) => formatUsd(value) : (value: number) => formatNumber(value);
  const axisTick = { fill: palette.ink2, fontSize: 11, fontFamily: palette.fontSans };
  const tooltip = (
    <Tooltip
      cursor={{ fill: palette.hover }}
      isAnimationActive={false}
      formatter={(value) => [format(Number(value)), metric === "cost" ? "Cost" : "Calls"]}
      labelFormatter={(label) => (groupBy === "day" ? shortDay(String(label)) : String(label))}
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
  );

  if (groupBy === "day") {
    return (
      <div className="h-56 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart data={[...data]} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
            <CartesianGrid vertical={false} stroke={palette.line} />
            <XAxis
              dataKey="key"
              tick={axisTick}
              tickLine={false}
              axisLine={{ stroke: palette.line }}
              tickFormatter={(value: string) => shortDay(value)}
              minTickGap={12}
            />
            <YAxis
              tick={axisTick}
              tickLine={false}
              axisLine={false}
              width={44}
              tickFormatter={(value: number) => (metric === "cost" ? `$${compactNumber.format(value)}` : compactNumber.format(value))}
            />
            {tooltip}
            <Bar dataKey={metric} fill={palette.accent} radius={[3, 3, 0, 0]} maxBarSize={28} isAnimationActive={false} />
          </BarChart>
        </ResponsiveContainer>
      </div>
    );
  }

  const height = Math.max(120, data.length * 30 + 32);
  return (
    <div className="w-full" style={{ height }}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={[...data]} layout="vertical" margin={{ top: 4, right: 12, bottom: 0, left: 0 }}>
          <CartesianGrid horizontal={false} stroke={palette.line} />
          <XAxis
            type="number"
            tick={axisTick}
            tickLine={false}
            axisLine={false}
            tickFormatter={(value: number) => (metric === "cost" ? `$${compactNumber.format(value)}` : compactNumber.format(value))}
          />
          <YAxis
            type="category"
            dataKey="key"
            width={156}
            tick={{ ...axisTick, fill: palette.ink, fontFamily: palette.fontMono }}
            tickLine={false}
            axisLine={false}
            tickFormatter={(value: string) => truncate(value, 22)}
          />
          {tooltip}
          <Bar
            dataKey={metric}
            barSize={14}
            radius={[0, 3, 3, 0]}
            isAnimationActive={false}
            shape={(props: BarShapeProps) => (
              <Rectangle {...props} fill={palette.series[props.index % palette.series.length] ?? palette.accent} />
            )}
          />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

function ChartCard({ label, children }: { label: string; children: ReactNode }) {
  return (
    <AdminSection label={label}>
      <AdminCard className="px-4 pt-4 pb-3">{children}</AdminCard>
    </AdminSection>
  );
}

export function UsageDashboard() {
  const [groupBy, setGroupBy] = useState<UsageGroupBy>("task");
  const [from, setFrom] = useState<string | null>(null);
  const [to, setTo] = useState<string | null>(null);
  const usage = useUsage({ group_by: groupBy, from, to });
  const palette = useChartPalette();

  const buckets: Bucket[] = usage.data?.buckets ?? [];
  const totals = usage.data?.totals;
  const chartData: ChartDatum[] = buckets.map((b) => ({ key: b.key, calls: b.calls, cost: b.cost_usd ?? 0 }));
  const noun = GROUP_NOUN[groupBy];
  const range =
    usage.data != null
      ? (usage.data.from ? ` from ${usage.data.from}` : "") + (usage.data.to ? ` to ${usage.data.to}` : "")
      : "";

  return (
    <div className="flex min-w-0 flex-col gap-7">
      <div className="flex flex-wrap items-end gap-x-5 gap-y-3">
        <SegmentedControl aria-label="Group by" value={groupBy} onValueChange={setGroupBy} options={GROUPINGS} />
        <div className="ml-auto flex flex-wrap items-center gap-x-2.5 gap-y-2">
          <div className="flex items-center gap-2">
            <Label htmlFor="usage-from" className="text-xs font-normal text-ink-2">
              From<span className="sr-only"> (inclusive)</span>
            </Label>
            <Input
              id="usage-from"
              type="date"
              title="From this day (inclusive)"
              className="h-8 w-[9.5rem] text-[0.8125rem] md:text-[0.8125rem]"
              value={from ?? ""}
              onChange={(e) => setFrom(e.target.value === "" ? null : e.target.value)}
            />
          </div>
          <div className="flex items-center gap-2">
            <Label htmlFor="usage-to" className="text-xs font-normal text-ink-2">
              to<span className="sr-only"> (exclusive)</span>
            </Label>
            <Input
              id="usage-to"
              type="date"
              title="Up to this day (exclusive)"
              className="h-8 w-[9.5rem] text-[0.8125rem] md:text-[0.8125rem]"
              value={to ?? ""}
              onChange={(e) => setTo(e.target.value === "" ? null : e.target.value)}
            />
          </div>
        </div>
      </div>

      <dl aria-label="Totals" className="grid grid-cols-2 gap-x-6 gap-y-4 px-1 sm:grid-cols-4">
        <Total label="calls" value={formatNumber(totals?.calls)} testId="usage-total-calls" />
        <Total label="input tokens" value={formatNumber(totals?.input_tokens)} />
        <Total label="output tokens" value={formatNumber(totals?.output_tokens)} />
        <Total label="cost" value={formatUsd(totals?.cost_usd)} />
      </dl>

      {usage.isPending ? (
        <div role="status" aria-label="Loading usage" className="flex flex-col gap-7 motion-safe:animate-pulse">
          <div className="h-56 rounded-lg bg-surface shadow-sm" />
          <div className="h-56 rounded-lg bg-surface shadow-sm" />
        </div>
      ) : usage.isError ? (
        <p role="alert" className="rounded-lg bg-danger-soft px-4 py-3 text-[0.8125rem] text-danger">
          {usage.error instanceof Error ? usage.error.message : "Could not load the usage."}
        </p>
      ) : buckets.length === 0 ? (
        <AdminCard className="flex flex-col gap-1 px-5 py-6">
          <p className="text-[0.875rem] font-[560] text-ink">No LLM calls{range === "" ? " yet" : range}</p>
          <p className="text-[0.8125rem] leading-[19px] text-ink-2">
            Calls, tokens and cost appear here as papers are analyzed and labelled, and as review pages are
            written.
          </p>
        </AdminCard>
      ) : (
        <>
          <ChartCard label={`Calls by ${noun}`}>
            <div role="img" aria-label={`Calls by ${noun}, bar chart; the table below lists the numbers`}>
              <UsageChart data={chartData} metric="calls" groupBy={groupBy} palette={palette} />
            </div>
          </ChartCard>
          <ChartCard label={`Cost (USD) by ${noun}`}>
            <div role="img" aria-label={`Cost by ${noun}, bar chart; the table below lists the numbers`}>
              <UsageChart data={chartData} metric="cost" groupBy={groupBy} palette={palette} />
            </div>
          </ChartCard>
          <AdminSection label="Buckets" aside={`${buckets.length} bucket${buckets.length === 1 ? "" : "s"}${range}`}>
            <AdminCard>
              <Table className="min-w-[36rem]">
                <TableHeader>
                  <TableRow className="border-line hover:bg-transparent">
                    <TableHead className={ADMIN_TH}>{groupBy === "day" ? "Day" : groupBy === "model" ? "Model" : "Task"}</TableHead>
                    <TableHead className={`${ADMIN_TH} text-right`}>Calls</TableHead>
                    <TableHead className={`${ADMIN_TH} text-right`}>Input tokens</TableHead>
                    <TableHead className={`${ADMIN_TH} text-right`}>Output tokens</TableHead>
                    <TableHead className={`${ADMIN_TH} text-right`}>Cost</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {buckets.map((b, index) => (
                    <TableRow key={b.key} className={ADMIN_ROW}>
                      <TableCell className={`${ADMIN_TD} font-mono text-xs`}>
                        <span className="flex items-center gap-2">
                          {groupBy !== "day" && (
                            <span
                              aria-hidden
                              className="size-[7px] shrink-0 rounded-full"
                              style={{ backgroundColor: palette.series[index % palette.series.length] }}
                            />
                          )}
                          {b.key}
                        </span>
                      </TableCell>
                      <TableCell className={`${ADMIN_TD} text-right tabular-nums`}>{formatNumber(b.calls)}</TableCell>
                      <TableCell className={`${ADMIN_TD} text-right tabular-nums`}>{formatNumber(b.input_tokens)}</TableCell>
                      <TableCell className={`${ADMIN_TD} text-right tabular-nums`}>{formatNumber(b.output_tokens)}</TableCell>
                      <TableCell className={`${ADMIN_TD} text-right tabular-nums`}>{formatUsd(b.cost_usd)}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </AdminCard>
          </AdminSection>
        </>
      )}
    </div>
  );
}
