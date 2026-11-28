/**
 * LLM usage dashboard (`GET /admin/usage?group_by=task|model|day&from=&to=` — design §12):
 * totals (calls, tokens, cost) plus charts and a table of the buckets for the selected grouping
 * and date range. Recharts renders the charts; the table keeps the numbers accessible (and
 * testable) regardless of chart size.
 */

import { useState } from "react";

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { formatNumber, formatUsd } from "@/components/admin/format";
import { useUsage, type UsageGroupBy } from "@/components/admin/use-admin";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

const GROUPINGS: { value: UsageGroupBy; label: string }[] = [
  { value: "task", label: "By task" },
  { value: "model", label: "By model" },
  { value: "day", label: "By day" },
];

export function UsageDashboard() {
  const [groupBy, setGroupBy] = useState<UsageGroupBy>("task");
  const [from, setFrom] = useState<string | null>(null);
  const [to, setTo] = useState<string | null>(null);
  const usage = useUsage({ group_by: groupBy, from, to });

  const buckets = usage.data?.buckets ?? [];
  const totals = usage.data?.totals;
  const chartData = buckets.map((b) => ({
    key: b.key,
    calls: b.calls,
    cost: b.cost_usd ?? 0,
  }));

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-end gap-4">
        <div className="flex flex-col gap-2">
          <Label htmlFor="usage-group-by">Group by</Label>
          <Select value={groupBy} onValueChange={(v) => setGroupBy(v as UsageGroupBy)}>
            <SelectTrigger id="usage-group-by" className="w-40">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {GROUPINGS.map((g) => (
                <SelectItem key={g.value} value={g.value}>
                  {g.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor="usage-from">From (inclusive)</Label>
          <Input
            id="usage-from"
            type="date"
            value={from ?? ""}
            onChange={(e) => setFrom(e.target.value === "" ? null : e.target.value)}
          />
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor="usage-to">To (exclusive)</Label>
          <Input
            id="usage-to"
            type="date"
            value={to ?? ""}
            onChange={(e) => setTo(e.target.value === "" ? null : e.target.value)}
          />
        </div>
      </div>

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Card>
          <CardHeader>
            <CardDescription>Calls</CardDescription>
            <CardTitle className="text-2xl">{formatNumber(totals?.calls)}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader>
            <CardDescription>Input tokens</CardDescription>
            <CardTitle className="text-2xl">{formatNumber(totals?.input_tokens)}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader>
            <CardDescription>Output tokens</CardDescription>
            <CardTitle className="text-2xl">{formatNumber(totals?.output_tokens)}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader>
            <CardDescription>Cost</CardDescription>
            <CardTitle className="text-2xl">{formatUsd(totals?.cost_usd)}</CardTitle>
          </CardHeader>
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Calls by {groupBy}</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="h-64 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chartData}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis dataKey="key" tick={{ fontSize: 11 }} interval={0} angle={-20} textAnchor="end" height={60} />
                  <YAxis tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Bar dataKey="calls" fill="#6366f1" name="calls" />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Cost (USD) by {groupBy}</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="h-64 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chartData}>
                  <CartesianGrid strokeDasharray="3 3" />
                  <XAxis dataKey="key" tick={{ fontSize: 11 }} interval={0} angle={-20} textAnchor="end" height={60} />
                  <YAxis tick={{ fontSize: 11 }} />
                  <Tooltip />
                  <Bar dataKey="cost" fill="#10b981" name="cost (USD)" />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Buckets</CardTitle>
          <CardDescription>
            {usage.data
              ? `${buckets.length} bucket${buckets.length === 1 ? "" : "s"}` +
                (usage.data.from ? ` from ${usage.data.from}` : "") +
                (usage.data.to ? ` to ${usage.data.to}` : "")
              : "—"}
          </CardDescription>
        </CardHeader>
        <CardContent>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{groupBy === "day" ? "Day" : groupBy === "model" ? "Model" : "Task"}</TableHead>
                <TableHead className="text-right">Calls</TableHead>
                <TableHead className="text-right">Input tokens</TableHead>
                <TableHead className="text-right">Output tokens</TableHead>
                <TableHead className="text-right">Cost</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {buckets.map((b) => (
                <TableRow key={b.key}>
                  <TableCell className="font-mono text-sm">{b.key}</TableCell>
                  <TableCell className="text-right">{formatNumber(b.calls)}</TableCell>
                  <TableCell className="text-right">{formatNumber(b.input_tokens)}</TableCell>
                  <TableCell className="text-right">{formatNumber(b.output_tokens)}</TableCell>
                  <TableCell className="text-right">{formatUsd(b.cost_usd)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  );
}
