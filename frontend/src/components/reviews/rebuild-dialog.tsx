/**
 * The review build confirm dialog (design §6.8; R2: the only way a review page is built — "Write
 * review" when the label has none, "Update now" / "Full rebuild" otherwise). The dialog fetches
 * the cost estimate (`POST .../review/rebuild {estimate_only: true}`) when it opens and shows
 * papers / estimated calls / estimated cost — and the *effective* mode when it differs from the
 * requested one (e.g. full when the label doubled since its last full build) — before anything
 * starts; confirming posts with `estimate_only: false`, which defers the build as a job on the
 * maintenance queue and returns its `review_build_runs` id (the label page then follows the
 * build in its status line).
 *
 * The dialog is controlled: the label header opens it from its build action, its More menu and
 * the status line's Retry.
 */

import { useEffect, useState } from "react";
// (DialogContent below only mounts while the dialog is open, so the body's mount effect runs
// exactly when the dialog opens.)

import { formatUsd } from "@/components/admin/format";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { useRebuildReviewPage, type ReviewBuildMode, type ReviewRebuildResponse } from "@/components/reviews/use-reviews";

export interface RebuildDialogOptions {
  labelId: string;
  mode: ReviewBuildMode;
  /** Dialog title (and confirm button) override, e.g. "Write review"; defaults to the mode's title. */
  title?: string;
  /** Dialog description override. */
  description?: string;
}

function defaultTitle(mode: ReviewBuildMode): string {
  return mode === "full" ? "Full rebuild" : "Update now (incremental)";
}

/** The confirm dialog, controlled. Its body mounts on open, so every opening fetches a fresh estimate. */
export function RebuildReviewDialog({
  open,
  onOpenChange,
  ...options
}: RebuildDialogOptions & { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="bg-popover">
        <RebuildDialogBody {...options} title={options.title ?? defaultTitle(options.mode)} onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}

function RebuildDialogBody({
  labelId,
  mode,
  title,
  description,
  onClose,
}: {
  labelId: string;
  mode: ReviewBuildMode;
  title: string;
  description?: string;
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

  const defaultDescription =
    mode === "full"
      ? "Rewrite the whole review from all of the label's papers (clustered for large labels). This costs more than an update."
      : "Work the papers labelled since the last build into the current review (your edits are kept).";

  const onConfirm = () => {
    rebuild.mutate(
      { mode, estimate_only: false },
      { onSuccess: (data) => setStarted(data) },
    );
  };

  const effectiveMode = started?.mode ?? estimate?.mode ?? mode;

  return (
    <>
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>{description ?? defaultDescription}</DialogDescription>
      </DialogHeader>

      {rebuild.isError && !started && estimate == null && (
        <div className="flex flex-wrap items-center gap-2">
          <p role="alert" className="text-sm text-danger">
            {rebuild.error instanceof Error ? rebuild.error.message : "Rebuild request failed."}
          </p>
          <Button type="button" variant="outline" size="sm" onClick={fetchEstimate} disabled={rebuild.isPending}>
            Retry estimate
          </Button>
        </div>
      )}
      {rebuild.isPending && estimate == null && !started && (
        <div role="status" aria-label="Estimating cost" className="flex flex-col gap-2 rounded-md bg-surface-2 px-4 py-3 motion-safe:animate-pulse">
          <span className="h-3 w-24 rounded-[6px] bg-surface-sunk" />
          <span className="h-3 w-64 max-w-full rounded-[6px] bg-surface-sunk" />
        </div>
      )}
      {estimate && !started && (
        <div className="rounded-md bg-surface-2 px-4 py-3 text-[0.8125rem] text-ink">
          <p className="caps mb-1">Estimate</p>
          <p>
            <strong className="font-semibold">{estimate.papers ?? 0}</strong> paper{estimate.papers === 1 ? "" : "s"},{" "}
            <strong className="font-semibold">{estimate.estimated_calls ?? 0}</strong> LLM call
            {(estimate.estimated_calls ?? 0) === 1 ? "" : "s"} — estimated cost{" "}
            <strong className="font-semibold">{formatUsd(estimate.estimated_cost_usd)}</strong>.
          </p>
          {estimate.mode !== mode && (
            <p className="mt-1 text-xs text-ink-2">
              Runs as a{" "}
              <strong className="font-semibold text-ink">
                {estimate.mode === "full" ? "full rebuild" : "incremental update"}
              </strong>{" "}
              (the label&apos;s paper count doubled since its last full build).
            </p>
          )}
          {estimate.basis && <p className="mt-1 text-xs text-ink-2">Basis: {estimate.basis}</p>}
        </div>
      )}
      {started && (
        <div role="status" className="rounded-md bg-accent-soft px-4 py-3 text-[0.8125rem] text-accent-ink">
          <p className="font-semibold">Build enqueued</p>
          <p className="mt-0.5">
            The {effectiveMode === "full" ? "full rebuild" : "incremental update"} waits on the maintenance
            queue (<span className="font-mono text-xs">run {started.run_id ?? "—"}</span>). Its progress shows under
            the label&apos;s title, and the review changes in place when it lands.
          </p>
        </div>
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
