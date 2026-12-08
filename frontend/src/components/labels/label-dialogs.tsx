/**
 * Label dialogs (design §9.5): create a label by hand in a pool, rename/describe a label (a
 * rename keeps the old name as an alias), and merge label X into Y within the same pool
 * (repoints papers, adds X's names as aliases of Y, moves X's review page into Y's history and
 * marks Y for a full rebuild). All three are controlled dialogs so pages and tests drive them
 * through `open` / `onOpenChange`.
 */

import { useState } from "react";

import { Field, TextArea } from "@/components/admin/fields";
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  useCreateLabel,
  useMergeLabel,
  usePoolLabels,
  useUpdateLabel,
  type LabelOut,
  type LabelPoolOut,
} from "@/components/labels/use-labels";

function MutationError({ error, fallback }: { error: unknown; fallback: string }) {
  return (
    <p role="alert" className="text-sm text-destructive">
      {error instanceof Error ? error.message : fallback}
    </p>
  );
}

/** `POST /api/v1/labels` — create a label by hand (`created_by = user`). */
export function CreateLabelDialog({
  open,
  onOpenChange,
  pools,
  defaultPoolId,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  pools: LabelPoolOut[];
  defaultPoolId?: string;
}) {
  const create = useCreateLabel();
  const [poolId, setPoolId] = useState<string>(defaultPoolId ?? "");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");

  const activePools = pools.filter((pool) => pool.archived_at == null);
  const valid = poolId !== "" && name.trim() !== "";

  const onSubmit = () => {
    create.mutate(
      { pool_id: poolId, name: name.trim(), description: description.trim() === "" ? null : description.trim() },
      {
        onSuccess: () => {
          onOpenChange(false);
          setName("");
          setDescription("");
        },
      },
    );
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="bg-popover">
        <DialogHeader>
          <DialogTitle>Create label</DialogTitle>
          <DialogDescription>
            A label created by hand is never removed by (re)labelling. Its name must not already be a
            label or an alias in the pool.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3">
          {create.isError && <MutationError error={create.error} fallback="Could not create the label." />}
          <Field label="Pool" htmlFor="create-label-pool">
            <Select value={poolId} onValueChange={setPoolId}>
              <SelectTrigger id="create-label-pool" className="w-full">
                <SelectValue placeholder="Choose a pool" />
              </SelectTrigger>
              <SelectContent>
                {activePools.map((pool) => (
                  <SelectItem key={pool.id} value={pool.id}>
                    {pool.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          <Field label="Name" htmlFor="create-label-name">
            <Input id="create-label-name" value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field label="Description" htmlFor="create-label-description" hint="Shown to the LLM when labelling.">
            <TextArea
              id="create-label-description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </Field>
        </div>
        <DialogFooter className="gap-2">
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button type="button" onClick={onSubmit} disabled={!valid || create.isPending}>
            {create.isPending ? "Creating…" : "Create label"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** `PATCH /api/v1/labels/{label_id}` — rename (old name becomes an alias) and/or describe. */
export function RenameLabelDialog({
  label,
  open,
  onOpenChange,
}: {
  label: LabelOut;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const update = useUpdateLabel(label.id);
  const [name, setName] = useState(label.name);
  const [description, setDescription] = useState(label.description ?? "");

  // Reset the form whenever the dialog opens for a (possibly different) label.
  const onOpenChangeBoth = (next: boolean) => {
    if (next) {
      setName(label.name);
      setDescription(label.description ?? "");
    }
    onOpenChange(next);
  };

  const nameChanged = name.trim() !== "" && name.trim() !== label.name;
  const descriptionChanged = description !== (label.description ?? "");
  const valid = (nameChanged || descriptionChanged) && (name.trim() !== "" || !nameChanged);

  const onSubmit = () => {
    update.mutate(
      {
        name: nameChanged ? name.trim() : undefined,
        description: descriptionChanged ? (description === "" ? null : description) : undefined,
      },
      { onSuccess: () => onOpenChange(false) },
    );
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChangeBoth}>
      <DialogContent className="bg-popover">
        <DialogHeader>
          <DialogTitle>Rename / describe “{label.name}”</DialogTitle>
          <DialogDescription>
            Renaming keeps the old name as an alias (the LLM resolves it to this label) and marks the
            review page for rebuild at the next run.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3">
          {update.isError && <MutationError error={update.error} fallback="Could not save the label." />}
          <Field label="Name" htmlFor="rename-label-name">
            <Input id="rename-label-name" value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field label="Description" htmlFor="rename-label-description">
            <TextArea
              id="rename-label-description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </Field>
        </div>
        <DialogFooter className="gap-2">
          <Button type="button" variant="outline" onClick={() => onOpenChangeBoth(false)}>
            Cancel
          </Button>
          <Button type="button" onClick={onSubmit} disabled={!valid || update.isPending}>
            {update.isPending ? "Saving…" : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/**
 * `POST /api/v1/labels/{label_id}/merge` — merge X into Y. The target picker only offers the
 * other non-merged labels of the same pool. The confirm text spells out what a merge does
 * (design §9.5). `onMerged` receives Y (e.g. to navigate to Y's page).
 */
export function MergeLabelDialog({
  label,
  open,
  onOpenChange,
  onMerged,
}: {
  label: LabelOut;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onMerged?: (target: LabelOut) => void;
}) {
  const merge = useMergeLabel(label.id);
  const poolLabels = usePoolLabels(label.pool_id);
  const [targetId, setTargetId] = useState<string>("");

  const onOpenChangeBoth = (next: boolean) => {
    if (next) setTargetId("");
    onOpenChange(next);
  };

  const candidates = (poolLabels.data ?? []).filter(
    (candidate) => candidate.id !== label.id && candidate.merged_into == null,
  );
  const target = candidates.find((candidate) => candidate.id === targetId) ?? null;

  const onSubmit = () => {
    if (target == null) return;
    merge.mutate(target.id, {
      onSuccess: (mergedInto) => {
        onMerged?.(mergedInto);
        onOpenChangeBoth(false);
      },
    });
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChangeBoth}>
      <DialogContent className="bg-popover">
        <DialogHeader>
          <DialogTitle>Merge “{label.name}” into…</DialogTitle>
          <DialogDescription>
            Merging repoints all of “{label.name}”&apos;s papers to the target, adds its name and
            aliases to the target, appends its review page to the target&apos;s revision history and
            marks the target for a full rebuild. “{label.name}” itself disappears from the pool.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3">
          {merge.isError && <MutationError error={merge.error} fallback="Could not merge the labels." />}
          <Field label="Merge into (same pool)" htmlFor="merge-label-target">
            <Select value={targetId} onValueChange={setTargetId}>
              <SelectTrigger id="merge-label-target" className="w-full">
                <SelectValue
                  placeholder={
                    poolLabels.isPending
                      ? "Loading labels…"
                      : candidates.length === 0
                        ? "No other label in this pool"
                        : "Choose a label"
                  }
                />
              </SelectTrigger>
              <SelectContent>
                {candidates.map((candidate) => (
                  <SelectItem key={candidate.id} value={candidate.id}>
                    {candidate.name} ({candidate.paper_count} paper{candidate.paper_count === 1 ? "" : "s"})
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
          {target && (
            <p className="text-xs text-muted-foreground">
              {label.paper_count} paper{label.paper_count === 1 ? "" : "s"} will move from “{label.name}”
              to “{target.name}”.
            </p>
          )}
        </div>
        <DialogFooter className="gap-2">
          <Button type="button" variant="outline" onClick={() => onOpenChangeBoth(false)}>
            Cancel
          </Button>
          <Button
            type="button"
            variant="destructive"
            onClick={onSubmit}
            disabled={target == null || merge.isPending}
          >
            {merge.isPending ? "Merging…" : target ? `Merge into ${target.name}` : "Merge"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
