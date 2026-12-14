/**
 * Label dialogs (design §9.5): create a label by hand in the vocabulary, rename/describe a
 * label (a rename keeps the old name as an alias), and merge label X into any other label Y of
 * the vocabulary (repoints papers, adds X's names as aliases of Y, moves X's review page into Y's
 * history and marks Y for a full rebuild). All three are controlled dialogs so pages and tests
 * drive them through `open` / `onOpenChange`.
 */

import { useMemo, useState } from "react";

import { labelMatches } from "@/components/papers/label-utils";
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
  useCreateLabel,
  useMergeLabel,
  useUpdateLabel,
  useVocabulary,
  type LabelOut,
} from "@/components/labels/use-labels";

function MutationError({ error, fallback }: { error: unknown; fallback: string }) {
  return (
    <p role="alert" className="text-sm text-destructive">
      {error instanceof Error ? error.message : fallback}
    </p>
  );
}

/** `POST /api/v1/labels` — create a label by hand in the vocabulary (`created_by = user`). */
export function CreateLabelDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const create = useCreateLabel();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");

  const valid = name.trim() !== "";

  const onSubmit = () => {
    create.mutate(
      { name: name.trim(), description: description.trim() === "" ? null : description.trim() },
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
            label or an alias in the vocabulary.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3">
          {create.isError && <MutationError error={create.error} fallback="Could not create the label." />}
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
  const valid = nameChanged || descriptionChanged;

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
 * A searchable picker over the whole vocabulary (names and aliases), for the merge dialog's
 * target: any other non-merged label.
 */
function MergeTargetPicker({
  excludeLabelId,
  value,
  onChange,
}: {
  excludeLabelId: string;
  value: string;
  onChange: (labelId: string) => void;
}) {
  const [query, setQuery] = useState("");
  const vocabulary = useVocabulary();
  const items = useMemo(() => vocabulary.data?.items ?? [], [vocabulary.data?.items]);
  const candidates = useMemo(
    () =>
      items.filter(
        (label) => label.id !== excludeLabelId && label.merged_into == null && labelMatches(label, query),
      ),
    [items, excludeLabelId, query],
  );
  const target = items.find((label) => label.id === value) ?? null;
  return (
    <div className="flex flex-col gap-2">
      <Input
        id="merge-label-target"
        value={query}
        onChange={(event) => setQuery(event.target.value)}
        placeholder={vocabulary.isPending ? "Loading labels…" : "Search labels…"}
        aria-label="Search the label to merge into"
        className="h-8"
      />
      <div role="listbox" aria-label="Merge target" className="flex max-h-52 flex-col overflow-auto">
        {candidates.map((label) => (
          <button
            key={label.id}
            type="button"
            role="option"
            aria-selected={label.id === value}
            className="flex items-center justify-between rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent focus-visible:bg-accent focus-visible:outline-none data-[selected=true]:bg-accent-soft"
            data-selected={label.id === value || undefined}
            onClick={() => {
              onChange(label.id);
              setQuery("");
            }}
          >
            <span className="truncate">{label.name}</span>
            <span className="ml-2 shrink-0 text-xs text-muted-foreground">
              {label.paper_count} paper{label.paper_count === 1 ? "" : "s"}
            </span>
          </button>
        ))}
        {!vocabulary.isPending && candidates.length === 0 && (
          <p className="px-2 py-1.5 text-sm text-muted-foreground">
            {query.trim() === "" ? "No other label in the vocabulary." : "No label matches."}
          </p>
        )}
      </div>
      {target !== null && (
        <p className="text-xs text-muted-foreground">
          {target.name} — {target.paper_count} paper{target.paper_count === 1 ? "" : "s"} carry it.
        </p>
      )}
    </div>
  );
}

/**
 * `POST /api/v1/labels/{label_id}/merge` — merge X into Y. The target picker searches the whole
 * vocabulary (any label but X itself). The confirm text spells out what a merge does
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
  const vocabulary = useVocabulary();
  const [targetId, setTargetId] = useState<string>("");

  const onOpenChangeBoth = (next: boolean) => {
    if (next) setTargetId("");
    onOpenChange(next);
  };

  const target = (vocabulary.data?.items ?? []).find(
    (candidate) => candidate.id === targetId && candidate.merged_into == null,
  );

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
            marks the target for a full rebuild. “{label.name}” itself disappears from the vocabulary.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-3">
          {merge.isError && <MutationError error={merge.error} fallback="Could not merge the labels." />}
          <div className="flex flex-col gap-2">
            <span className="text-sm font-medium text-ink">Merge into</span>
            <MergeTargetPicker excludeLabelId={label.id} value={targetId} onChange={setTargetId} />
          </div>
          {target != null && (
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
            {merge.isPending ? "Merging…" : target != null ? `Merge into ${target.name}` : "Merge"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
