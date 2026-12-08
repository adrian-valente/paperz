/**
 * Bulk reprocess dialog (design §6.7): choose a filter (stale / never analyzed / all papers with
 * a PDF), fetch the cost estimate (`POST /admin/reprocess/estimate`) and show it — papers,
 * estimated cost, and the basis — then confirm (`POST /admin/reprocess`), which enqueues the
 * papers as `reprocess` queue items (priority 80), so the one-paper-at-a-time rule holds.
 */

import { Link } from "@tanstack/react-router";
import { useState } from "react";
import { Play } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { formatUsd } from "@/components/admin/format";
import { StatusDot } from "@/components/primitives/status-dot";
import {
  useBulkReprocess,
  useEstimateReprocess,
  type BulkReprocessResponse,
  type ReprocessEstimate,
  type ReprocessFilter,
} from "@/components/admin/use-admin";

const FILTERS: { value: ReprocessFilter; label: string; hint: string }[] = [
  { value: "stale", label: "Stale outputs", hint: "Papers whose analysis is marked stale after a taxonomy, prompt or model change." },
  { value: "never_analyzed", label: "Never analyzed", hint: "Papers with a PDF but no analysis output yet." },
  { value: "all", label: "All papers with a PDF", hint: "Every paper that has a PDF." },
];

export function BulkReprocessDialog() {
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState<ReprocessFilter>("stale");
  const [estimate, setEstimate] = useState<ReprocessEstimate | null>(null);
  const [result, setResult] = useState<BulkReprocessResponse | null>(null);
  const estimateMutation = useEstimateReprocess();
  const reprocessMutation = useBulkReprocess();

  const onFilterChange = (value: ReprocessFilter) => {
    setFilter(value);
    setEstimate(null);
    setResult(null);
  };

  const onEstimate = () => {
    setResult(null);
    estimateMutation.mutate(
      { filter },
      { onSuccess: (data) => setEstimate(data) },
    );
  };

  const onConfirm = () => {
    reprocessMutation.mutate(
      { filter },
      { onSuccess: (data) => setResult(data) },
    );
  };

  const plural = (count: number) => `${count} paper${count === 1 ? "" : "s"}`;

  return (
    <div className="flex flex-col gap-3">
      <p className="text-[0.8125rem] leading-[19px] text-ink-2">
        Re-run analysis for stale, never-analyzed or all PDF-backed papers. The estimated cost is shown before
        anything is enqueued; the papers go through the queue (priority 80), one at a time.
      </p>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Dialog open={open} onOpenChange={setOpen}>
          <DialogTrigger asChild>
            <Button type="button" variant="outline" size="sm">
              <Play aria-hidden />
              Bulk reprocess…
            </Button>
          </DialogTrigger>
          <DialogContent className="bg-popover sm:max-w-md">
            <DialogHeader>
              <DialogTitle>Bulk reprocess papers</DialogTitle>
              <DialogDescription>
                Enqueue the matching papers as reprocess queue items (priority 80), so they go through the
                queue one at a time. The estimate is shown before anything starts.
              </DialogDescription>
            </DialogHeader>

            <div className="flex flex-col gap-1.5">
              <Label htmlFor="reprocess-filter" className="text-[0.8125rem] font-[560]">
                Filter
              </Label>
              <Select value={filter} onValueChange={(v) => onFilterChange(v as ReprocessFilter)}>
                <SelectTrigger id="reprocess-filter" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {FILTERS.map((f) => (
                    <SelectItem key={f.value} value={f.value}>
                      {f.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-xs text-ink-2">{FILTERS.find((f) => f.value === filter)?.hint}</p>
            </div>

            {estimateMutation.isError && (
              <p role="alert" className="text-[0.8125rem] text-danger">
                {estimateMutation.error instanceof Error
                  ? estimateMutation.error.message
                  : "Could not fetch the estimate."}
              </p>
            )}
            {estimate && (
              <section aria-label="Estimate" className="flex flex-col gap-2 rounded-sm bg-surface-2 px-4 py-3">
                <h3 className="caps">Estimate</h3>
                <dl className="grid grid-cols-2 gap-3">
                  <div className="flex flex-col-reverse gap-0.5">
                    <dt className="text-xs text-ink-2">paper{estimate.papers === 1 ? "" : "s"} match</dt>
                    <dd className="text-lg leading-6 font-semibold text-ink tabular-nums">{estimate.papers}</dd>
                  </div>
                  <div className="flex flex-col-reverse gap-0.5">
                    <dt className="text-xs text-ink-2">estimated cost</dt>
                    <dd className="text-lg leading-6 font-semibold text-ink tabular-nums">
                      {formatUsd(estimate.estimated_cost_usd)}
                    </dd>
                  </div>
                </dl>
                <p className="text-xs text-ink-2">Basis: {estimate.basis}</p>
              </section>
            )}
            {reprocessMutation.isError && (
              <p role="alert" className="text-[0.8125rem] text-danger">
                {reprocessMutation.error instanceof Error ? reprocessMutation.error.message : "Reprocess failed."}
              </p>
            )}
            {result && (
              <section aria-label="Enqueued" role="status" className="flex flex-col gap-1 rounded-sm bg-accent-soft px-4 py-3">
                <h3 className="text-[0.8125rem] font-[560] text-accent-ink">Enqueued</h3>
                <p className="text-[0.8125rem] text-ink">
                  {plural(result.enqueued)} enqueued as reprocess queue items (priority 80). Watch progress on{" "}
                  <Link to="/queue" className="font-[560] text-accent-text underline-offset-2 hover:underline">
                    Activity
                  </Link>
                  .
                </p>
              </section>
            )}

            <DialogFooter className="gap-2">
              <Button type="button" variant="outline" onClick={onEstimate} disabled={estimateMutation.isPending}>
                {estimateMutation.isPending ? "Estimating…" : "Estimate cost"}
              </Button>
              <Button type="button" onClick={onConfirm} disabled={reprocessMutation.isPending || estimate == null}>
                {reprocessMutation.isPending
                  ? "Enqueueing…"
                  : `Reprocess${estimate != null ? ` ${plural(estimate.papers)}` : ""}`}
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
        {reprocessMutation.isPending ? (
          <p role="status" className="flex items-center gap-2 text-[0.8125rem] text-ink-2">
            <StatusDot tone="accent" />
            Enqueueing {estimate != null ? plural(estimate.papers) : "the papers"}…
          </p>
        ) : (
          result && (
            <p className="flex items-center gap-2 text-[0.8125rem] text-ink-2">
              <StatusDot tone="accent" />
              {plural(result.enqueued)} enqueued for reprocessing ·{" "}
              <Link to="/queue" className="font-[560] text-accent-text underline-offset-2 hover:underline">
                Follow on Activity
              </Link>
            </p>
          )
        )}
      </div>
    </div>
  );
}
