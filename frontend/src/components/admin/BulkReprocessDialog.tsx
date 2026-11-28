/**
 * Bulk reprocess dialog (design §6.7): choose a filter (stale / never analyzed / all papers with
 * a PDF), fetch the cost estimate (`POST /admin/reprocess/estimate`) and show it — papers,
 * estimated cost, and the basis — then confirm (`POST /admin/reprocess`), which enqueues the
 * papers as `reprocess` queue items (priority 80), so the one-paper-at-a-time rule holds.
 */

import { useState } from "react";
import { Play } from "lucide-react";

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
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
import {
  useBulkReprocess,
  useEstimateReprocess,
  type BulkReprocessResponse,
  type ReprocessEstimate,
  type ReprocessFilter,
} from "@/components/admin/use-admin";

const FILTERS: { value: ReprocessFilter; label: string; hint: string }[] = [
  { value: "stale", label: "Stale outputs", hint: "papers whose analysis is marked stale after a taxonomy/prompt/model change" },
  { value: "never_analyzed", label: "Never analyzed", hint: "papers with a PDF but no analysis output yet" },
  { value: "all", label: "All papers with a PDF", hint: "every paper that has a PDF" },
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

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button type="button" variant="outline">
          <Play aria-hidden />
          Bulk reprocess…
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Bulk reprocess papers</DialogTitle>
          <DialogDescription>
            Enqueue the matching papers as reprocess queue items (priority 80), so they go through
            the queue one at a time. The estimate is shown before anything starts.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-col gap-2">
          <Label htmlFor="reprocess-filter">Filter</Label>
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
          <p className="text-xs text-muted-foreground">
            {FILTERS.find((f) => f.value === filter)?.hint}
          </p>
        </div>

        {estimateMutation.isError && (
          <p role="alert" className="text-sm text-destructive">
            {estimateMutation.error instanceof Error
              ? estimateMutation.error.message
              : "Could not fetch the estimate."}
          </p>
        )}
        {estimate && (
          <Alert>
            <AlertTitle>Estimate</AlertTitle>
            <AlertDescription>
              <p>
                <strong>{estimate.papers}</strong> paper{estimate.papers === 1 ? "" : "s"} match this
                filter — estimated cost <strong>{formatUsd(estimate.estimated_cost_usd)}</strong>.
              </p>
              <p className="mt-1 text-xs">Basis: {estimate.basis}</p>
            </AlertDescription>
          </Alert>
        )}
        {reprocessMutation.isError && (
          <p role="alert" className="text-sm text-destructive">
            {reprocessMutation.error instanceof Error
              ? reprocessMutation.error.message
              : "Reprocess failed."}
          </p>
        )}
        {result && (
          <Alert>
            <AlertTitle>Enqueued</AlertTitle>
            <AlertDescription>
              {result.enqueued} paper{result.enqueued === 1 ? "" : "s"} enqueued as reprocess queue
              items (priority 80). Watch progress on the queue page.
            </AlertDescription>
          </Alert>
        )}

        <DialogFooter className="gap-2">
          <Button
            type="button"
            variant="outline"
            onClick={onEstimate}
            disabled={estimateMutation.isPending}
          >
            {estimateMutation.isPending ? "Estimating…" : "Estimate cost"}
          </Button>
          <Button
            type="button"
            onClick={onConfirm}
            disabled={reprocessMutation.isPending || estimate == null}
          >
            {reprocessMutation.isPending
              ? "Enqueueing…"
              : `Reprocess${estimate != null ? ` ${estimate.papers} paper${estimate.papers === 1 ? "" : "s"}` : ""}`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
