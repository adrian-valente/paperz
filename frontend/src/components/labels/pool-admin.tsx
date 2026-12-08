/**
 * Admin pool dialogs (design §4.5/§6.5c, sprint-3 decisions; R3 manual pools): create/edit a
 * label pool — including the "Labelled automatically by the LLM" switch (off = manual pool: the
 * LLM never labels it, only humans put its labels on papers; editing description or guidance of
 * an auto-labelled pool bumps the pool version and marks its labellings stale — the dialog
 * warns) — archive a pool with a confirm, and "Label existing papers" (the labelling backfill,
 * never offered for a manual pool) with the cost estimate shown before anything is enqueued,
 * then a success note with the number enqueued.
 */

import { useEffect, useState } from "react";

import { formatUsd } from "@/components/admin/format";
import { Field, TextArea } from "@/components/admin/fields";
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
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  useArchiveLabelPool,
  useCreateLabelPool,
  useLabelPoolPapers,
  useUpdateLabelPool,
  type LabelPoolOut,
  type LabelPapersResponse,
} from "@/components/labels/use-labels";

function MutationError({ error, fallback }: { error: unknown; fallback: string }) {
  return (
    <p role="alert" className="text-sm text-destructive">
      {error instanceof Error ? error.message : fallback}
    </p>
  );
}

/**
 * Create (`pool == null`) or edit a pool. The stale warning shows when the edit changes the
 * description or guidance of a pool that stays LLM-labelled (the API then bumps `version` and
 * marks the pool's labellings stale). Unchecking "Labelled automatically by the LLM" makes the
 * pool manual (R3): the LLM never labels it and "Label existing papers" is not offered.
 */
export function PoolDialog({
  open,
  onOpenChange,
  pool,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** The pool being edited, or null to create a new one. */
  pool: LabelPoolOut | null;
}) {
  const create = useCreateLabelPool();
  // Always called (hooks order); only used when `pool` is set.
  const update = useUpdateLabelPool(pool?.id ?? "");
  const mutation = pool != null ? update : create;
  // Initialized from the pool (the dialog can mount already open); re-synced on every open.
  const [name, setName] = useState(pool?.name ?? "");
  const [description, setDescription] = useState(pool?.description ?? "");
  const [guidance, setGuidance] = useState(pool?.guidance ?? "");
  const [autoLabel, setAutoLabel] = useState(pool?.auto_label ?? true);
  const [maxLabels, setMaxLabels] = useState(pool != null ? String(pool.max_labels_per_paper) : "5");
  const [formError, setFormError] = useState<string | null>(null);

  const onOpenChangeBoth = (next: boolean) => {
    if (next) {
      setName(pool?.name ?? "");
      setDescription(pool?.description ?? "");
      setGuidance(pool?.guidance ?? "");
      setAutoLabel(pool?.auto_label ?? true);
      setMaxLabels(pool != null ? String(pool.max_labels_per_paper) : "5");
      setFormError(null);
    }
    onOpenChange(next);
  };

  // `Number`, not `parseInt`: "2.5" survives in the number input and must be rejected, not
  // truncated to 2.
  const maxNumber = Number(maxLabels);
  const maxValid = maxLabels.trim() !== "" && Number.isInteger(maxNumber) && maxNumber >= 1;
  const nameValid = name.trim() !== "";
  // Only relevant while the pool is (or stays) LLM-labelled: a manual pool is never backfilled.
  const staleWarning =
    pool != null &&
    autoLabel &&
    (description !== (pool.description ?? "") || guidance !== (pool.guidance ?? ""));

  const onSubmit = () => {
    if (!nameValid) {
      setFormError("The pool needs a name.");
      return;
    }
    if (!maxValid) {
      setFormError("Max labels per paper must be a whole number of at least 1.");
      return;
    }
    setFormError(null);
    const body = {
      name: name.trim(),
      description: description === "" ? null : description,
      guidance: guidance === "" ? null : guidance,
      auto_label: autoLabel,
      max_labels_per_paper: maxNumber,
    };
    if (pool != null && update != null) {
      update.mutate(
        {
          name: body.name !== pool.name ? body.name : undefined,
          description: body.description !== (pool.description ?? null) ? body.description : undefined,
          guidance: body.guidance !== (pool.guidance ?? null) ? body.guidance : undefined,
          auto_label: body.auto_label !== pool.auto_label ? body.auto_label : undefined,
          max_labels_per_paper:
            body.max_labels_per_paper !== pool.max_labels_per_paper ? body.max_labels_per_paper : undefined,
        },
        { onSuccess: () => onOpenChangeBoth(false) },
      );
    } else {
      create.mutate(body, { onSuccess: () => onOpenChangeBoth(false) });
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChangeBoth}>
      <DialogContent className="bg-popover">
        <DialogHeader>
          <DialogTitle>{pool != null ? `Edit pool “${pool.name}”` : "Create label pool"}</DialogTitle>
          <DialogDescription>
            The guidance is rendered into the labelling prompt for every paper. The pool starts
            empty; labelling of existing papers is the separate bulk action. Turn the automatic
            labelling off for a “my labels”-style pool that only you fill.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3">
          {mutation?.isError && (
            <MutationError
              error={mutation.error}
              fallback={pool != null ? "Could not save the pool." : "Could not create the pool."}
            />
          )}
          {formError && (
            <p role="alert" className="text-sm text-destructive">
              {formError}
            </p>
          )}
          {staleWarning && (
            <Alert>
              <AlertTitle>Labellings become stale</AlertTitle>
              <AlertDescription>
                Changing the description or guidance bumps the pool version (v{pool.version} → v
                {pool.version + 1}) and marks its labellings stale — relabel them with “Label existing
                papers”.
              </AlertDescription>
            </Alert>
          )}
          <Field label="Name" htmlFor="pool-name">
            <Input id="pool-name" value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field label="Description" htmlFor="pool-description">
            <TextArea id="pool-description" value={description} onChange={(e) => setDescription(e.target.value)} />
          </Field>
          <Field
            label="Guidance for the LLM"
            htmlFor="pool-guidance"
            hint={
              autoLabel
                ? "E.g. “short, reusable names; prefer existing labels”."
                : "Only used when the pool is labelled automatically."
            }
          >
            <TextArea id="pool-guidance" value={guidance} onChange={(e) => setGuidance(e.target.value)} />
          </Field>
          <div className="flex items-center gap-2">
            <input
              id="pool-auto-label"
              type="checkbox"
              className="size-4 accent-primary"
              checked={autoLabel}
              onChange={(e) => setAutoLabel(e.target.checked)}
            />
            <Label htmlFor="pool-auto-label" className="cursor-pointer font-normal">
              Labelled automatically by the LLM
            </Label>
          </div>
          {!autoLabel && (
            <p className="text-xs text-muted-foreground">
              Manual pool: the LLM never assigns or creates its labels and never labels papers with
              it — you put its labels on papers yourself (e.g. “AI Benchmark”).
            </p>
          )}
          <Field label="Max labels per paper" htmlFor="pool-max-labels">
            <Input
              id="pool-max-labels"
              type="number"
              min={1}
              step={1}
              value={maxLabels}
              onChange={(e) => setMaxLabels(e.target.value)}
            />
          </Field>
        </div>
        <DialogFooter className="gap-2">
          <Button type="button" variant="outline" onClick={() => onOpenChangeBoth(false)}>
            Cancel
          </Button>
          <Button
            type="button"
            onClick={onSubmit}
            disabled={mutation?.isPending ?? false}
          >
            {mutation?.isPending ? "Saving…" : pool != null ? "Save pool" : "Create pool"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** `POST /api/v1/label-pools/{pool_id}/archive` — archived pools stop receiving labellings. */
export function ArchivePoolDialog({
  pool,
  open,
  onOpenChange,
}: {
  pool: LabelPoolOut;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const archive = useArchiveLabelPool(pool.id);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="bg-popover">
        <DialogHeader>
          <DialogTitle>Archive pool “{pool.name}”?</DialogTitle>
          <DialogDescription>
            The pool stops receiving labellings; its {pool.label_count} label
            {pool.label_count === 1 ? "" : "s"} and their review pages stay available. This cannot be
            undone from the UI.
          </DialogDescription>
        </DialogHeader>
        {archive.isError && <MutationError error={archive.error} fallback="Could not archive the pool." />}
        <DialogFooter className="gap-2">
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            type="button"
            variant="destructive"
            onClick={() => archive.mutate(undefined, { onSuccess: () => onOpenChange(false) })}
            disabled={archive.isPending}
          >
            {archive.isPending ? "Archiving…" : "Archive pool"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/**
 * `POST /api/v1/label-pools/{pool_id}/label-papers` — the labelling backfill (design §6.5c).
 * Opens by fetching the estimate (`estimate_only=true`: papers, calls, cost, basis); confirming
 * posts with `estimate_only=false` and shows how many papers were enqueued (each as a
 * `reprocess` queue item restricted to the `label` sub-step, one paper at a time in the queue).
 */
export function BackfillDialog({
  pool,
  open,
  onOpenChange,
}: {
  pool: LabelPoolOut;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="bg-popover">
        {/* Mounted only while open, so the estimate is fetched fresh on every open. */}
        <BackfillDialogBody pool={pool} onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}

function BackfillDialogBody({ pool, onClose }: { pool: LabelPoolOut; onClose: () => void }) {
  const backfill = useLabelPoolPapers(pool.id);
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
        <DialogTitle>Label existing papers — “{pool.name}”</DialogTitle>
        <DialogDescription>
          Enqueues one reprocess item per paper, restricted to the labelling sub-step (other,
          possibly stale sub-steps are not re-run), so papers go through the queue one at a time.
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
