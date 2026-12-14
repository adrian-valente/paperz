/**
 * The labelling backfill dialog (design §6.5c): "Label existing papers" on the Labelling admin
 * page. `POST /api/v1/labelling/label-papers` — opens by fetching the estimate
 * (`estimate_only=true`: papers, calls, cost, basis); confirming posts with
 * `estimate_only=false` and shows how many papers were enqueued (each as a `reprocess` queue
 * item restricted to the `label` sub-step, one paper at a time in the queue).
 */

import { useEffect, useState } from "react";

import { formatUsd } from "@/components/admin/format";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useLabelPapers, type LabelPapersResponse } from "@/components/labels/use-labels";

function MutationError({ error, fallback }: { error: unknown; fallback: string }) {
  return (
    <p role="alert" className="text-sm text-destructive">
      {error instanceof Error ? error.message : fallback}
    </p>
  );
}

/**
 * `POST /api/v1/labelling/label-papers` — the labelling backfill (design §6.5c).
 * Opens by fetching the estimate; confirming enqueues the reprocess items and shows the count.
 */
export function BackfillDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="bg-popover">
        {/* Mounted only while open, so the estimate is fetched fresh on every open. */}
        <BackfillDialogBody onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}

function BackfillDialogBody({ onClose }: { onClose: () => void }) {
  const backfill = useLabelPapers();
  const [estimate, setEstimate] = useState<LabelPapersResponse | null>(null);
  const [enqueued, setEnqueued] = useState<LabelPapersResponse | null>(null);

  const fetchEstimate = () => {
    backfill.mutate(
      { estimate_only: true },
      { onSuccess: (data) => setEstimate(data) },
    );
  };

  // Fetch the estimate on mount (= every time the dialog opens).
  useEffect(() => {
    fetchEstimate();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const onConfirm = () => {
    backfill.mutate(
      { estimate_only: false },
      { onSuccess: (data) => setEnqueued(data) },
    );
  };

  return (
    <>
      <DialogHeader>
        <DialogTitle>Label existing papers</DialogTitle>
        <DialogDescription>
          Enqueues one reprocess item per library paper whose labelling is not current, restricted to
          the labelling sub-step (other, possibly stale sub-steps are not re-run), so papers go
          through the queue one at a time.
        </DialogDescription>
      </DialogHeader>
      {backfill.isError && !enqueued && estimate == null && (
        <div className="flex flex-wrap items-center gap-2">
          <MutationError error={backfill.error} fallback="The backfill request failed." />
          <Button type="button" variant="outline" size="sm" onClick={fetchEstimate} disabled={backfill.isPending}>
            Retry estimate
          </Button>
        </div>
      )}
      {backfill.isPending && estimate == null && enqueued == null && (
        <p className="text-sm text-muted-foreground">Estimating cost…</p>
      )}
      {estimate && !enqueued && (
        <Alert>
          <AlertTitle>Estimate</AlertTitle>
          <AlertDescription>
            <p>
              <strong>{estimate.papers}</strong> paper{estimate.papers === 1 ? "" : "s"} will be
              labelled — <strong>{estimate.estimated_calls}</strong> LLM call
              {estimate.estimated_calls === 1 ? "" : "s"}, estimated cost{" "}
              <strong>{formatUsd(estimate.estimated_cost_usd)}</strong>.
            </p>
            {estimate.basis && <p className="mt-1 text-xs">Basis: {estimate.basis}</p>}
          </AlertDescription>
        </Alert>
      )}
      {enqueued && (
        <Alert>
          <AlertTitle>Enqueued</AlertTitle>
          <AlertDescription>
            {enqueued.enqueued ?? 0} paper{enqueued.enqueued === 1 ? "" : "s"} enqueued as reprocess
            queue items (label sub-step only). Watch progress on the queue page.
          </AlertDescription>
        </Alert>
      )}
      <DialogFooter className="gap-2">
        <Button type="button" variant="outline" onClick={onClose}>
          Close
        </Button>
        {!enqueued && (
          <Button
            type="button"
            onClick={onConfirm}
            disabled={backfill.isPending || estimate == null}
          >
            {backfill.isPending && estimate != null
              ? "Enqueueing…"
              : `Label ${estimate?.papers ?? ""} paper${(estimate?.papers ?? 0) === 1 ? "" : "s"}`}
          </Button>
        )}
      </DialogFooter>
    </>
  );
}
