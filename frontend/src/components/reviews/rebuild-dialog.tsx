/**
 * "Rebuild now" buttons + confirm dialog for a label's review page (design §6.8). The dialog
 * fetches the cost estimate (`POST .../review/rebuild {estimate_only: true}`) when it opens and
 * shows papers / estimated calls / estimated cost before anything starts; confirming posts with
 * `estimate_only: false`, which defers the build as a job on the maintenance queue and returns
 * its `review_build_runs` id.
 */

import { useEffect, useState } from "react";
// (DialogContent below only mounts while the dialog is open, so the body's mount effect runs
// exactly when the dialog opens.)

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
  DialogTrigger,
} from "@/components/ui/dialog";
import { useRebuildReviewPage, type ReviewBuildMode, type ReviewRebuildResponse } from "@/components/reviews/use-reviews";

export function RebuildReviewButton({
  labelId,
  mode,
  children,
  variant,
}: {
  labelId: string;
  mode: ReviewBuildMode;
  children: React.ReactNode;
  variant?: "default" | "outline" | "secondary";
}) {
  const [open, setOpen] = useState(false);
  const title = mode === "full" ? "Full rebuild" : "Update now (incremental)";
  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button type="button" variant={variant ?? "outline"} size="sm">
          {children}
        </Button>
      </DialogTrigger>
      <DialogContent>
        {/* Mounted only while open (radix unmounts the content on close), so its mount effect
            fetches a fresh estimate every time the dialog opens. */}
        <RebuildDialogBody labelId={labelId} mode={mode} title={title} onClose={() => setOpen(false)} />
      </DialogContent>
    </Dialog>
  );
}

function RebuildDialogBody({
  labelId,
  mode,
  title,
  onClose,
}: {
  labelId: string;
  mode: ReviewBuildMode;
  title: string;
  onClose: () => void;
}) {
  const [estimate, setEstimate] = useState<ReviewRebuildResponse | null>(null);
  const [started, setStarted] = useState<ReviewRebuildResponse | null>(null);
  const rebuild = useRebuildReviewPage(labelId);

  const fetchEstimate = () => {
    rebuild.mutate(
      { mode, estimate_only: true },
      { onSuccess: (data) => setEstimate(data) },
    );
  };

  // Fetch the estimate on mount (= every time the dialog opens).
  useEffect(() => {
    fetchEstimate();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const description =
    mode === "full"
      ? "Rebuild the whole page from all of the label's papers (clustered for large labels). This costs more than an incremental update."
      : "Integrate the papers labelled since the last build into the current page (human edits are preserved).";

  const onConfirm = () => {
    rebuild.mutate(
      { mode, estimate_only: false },
      { onSuccess: (data) => setStarted(data) },
    );
  };

  return (
    <>
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>{description}</DialogDescription>
      </DialogHeader>

      {rebuild.isError && !started && estimate == null && (
        <div className="flex flex-wrap items-center gap-2">
          <p role="alert" className="text-sm text-destructive">
            {rebuild.error instanceof Error ? rebuild.error.message : "Rebuild request failed."}
          </p>
          <Button type="button" variant="outline" size="sm" onClick={fetchEstimate} disabled={rebuild.isPending}>
            Retry estimate
          </Button>
        </div>
      )}
      {rebuild.isPending && estimate == null && !started && (
        <p className="text-sm text-muted-foreground">Estimating cost…</p>
      )}
      {estimate && !started && (
        <Alert>
          <AlertTitle>Estimate</AlertTitle>
          <AlertDescription>
            <p>
              <strong>{estimate.papers ?? 0}</strong> paper{estimate.papers === 1 ? "" : "s"},{" "}
              <strong>{estimate.estimated_calls ?? 0}</strong> LLM call
              {(estimate.estimated_calls ?? 0) === 1 ? "" : "s"} — estimated cost{" "}
              <strong>{formatUsd(estimate.estimated_cost_usd)}</strong>.
            </p>
            {estimate.basis && <p className="mt-1 text-xs">Basis: {estimate.basis}</p>}
          </AlertDescription>
        </Alert>
      )}
      {started && (
        <Alert>
          <AlertTitle>Build enqueued</AlertTitle>
          <AlertDescription>
            The {mode === "full" ? "full rebuild" : "incremental update"} was deferred as a job on
            the maintenance queue (run {started.run_id ?? "—"}). The page refreshes here when the
            build lands.
          </AlertDescription>
        </Alert>
      )}

      <DialogFooter className="gap-2">
        <Button type="button" variant="outline" onClick={onClose}>
          Close
        </Button>
        {!started && (
          <Button
            type="button"
            onClick={onConfirm}
            disabled={rebuild.isPending || estimate == null}
          >
            {rebuild.isPending && estimate != null ? "Starting…" : title}
          </Button>
        )}
      </DialogFooter>
    </>
  );
}
