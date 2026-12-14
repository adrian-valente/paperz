/**
 * The label pickers (design §4.5, §9.5): searchable selectors over the whole vocabulary (one
 * flat list), matching names **and aliases** (a renamed/merged label still resolves, §9.5).
 *
 * - {@link LabelSearch} is the body of the paper page's "+ Add" popover: pick an existing label
 *   of the vocabulary or create a new one by name, which the parent sends as
 *   `POST /papers/{id}/labels` (`label_id` or `name`).
 * - {@link LabelCombobox} is the filter/highlight control (library, search, graph): pick one
 *   label of the vocabulary or clear back to "all".
 *
 * Both list `GET /api/v1/labels` (one page of 200, via `useVocabulary`) and filter it
 * client-side.
 */

import { useMemo, useState } from "react";

import { labelExactMatch, labelMatches } from "@/components/papers/label-utils";
import type { LabelOut, PaperLabelAddRequest } from "@/components/papers/use-paper-labels";
import { useVocabulary } from "@/components/labels/use-labels";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

function filterLabels(
  labels: readonly LabelOut[],
  query: string,
  excludeLabelIds?: ReadonlySet<string>,
): LabelOut[] {
  return labels.filter(
    (label) => label.merged_into == null && !excludeLabelIds?.has(label.id) && labelMatches(label, query),
  );
}

/**
 * The paper page's label search (the body of the "+ Add" popover): lists the vocabulary's labels
 * (search over names + aliases, excluding labels the paper already carries) and offers to create
 * the searched name as a new label. `onAdd` receives the `POST /papers/{id}/labels` body either
 * way.
 */
export function LabelSearch({
  excludeLabelIds,
  onAdd,
  disabled,
}: {
  /** Label ids the paper already carries (hidden from the list). */
  excludeLabelIds?: ReadonlySet<string>;
  onAdd: (request: PaperLabelAddRequest) => void;
  disabled?: boolean;
}) {
  const [query, setQuery] = useState("");
  const vocabulary = useVocabulary();
  const items = vocabulary.data?.items;
  const matches = useMemo(
    () => filterLabels(items ?? [], query, excludeLabelIds),
    [items, query, excludeLabelIds],
  );
  const trimmed = query.trim();
  const exact = (items ?? []).some((label) => labelExactMatch(label, trimmed));

  const choose = (request: PaperLabelAddRequest) => {
    onAdd(request);
    setQuery("");
  };

  return (
    <div className="flex flex-col">
      <Input
        value={query}
        onChange={(event) => setQuery(event.target.value)}
        placeholder="Search labels…"
        aria-label="Search labels"
        className="mb-2 h-8"
        disabled={disabled}
      />
      <div className="flex max-h-60 flex-col overflow-auto">
        {matches.map((label) => (
          <button
            key={label.id}
            type="button"
            disabled={disabled}
            className="flex items-center justify-between rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"
            onClick={() => choose({ label_id: label.id })}
          >
            <span className="truncate">{label.name}</span>
            {(label.aliases ?? []).length > 0 && (
              <span className="ml-2 shrink-0 text-xs text-muted-foreground">
                aka {(label.aliases ?? []).join(", ")}
              </span>
            )}
          </button>
        ))}
        {trimmed !== "" && !exact && (
          <button
            type="button"
            disabled={disabled}
            className="rounded-sm px-2 py-1.5 text-left text-sm text-accent-text hover:bg-accent focus-visible:bg-accent focus-visible:outline-none"
            onClick={() => choose({ name: trimmed })}
          >
            Create “{trimmed}”
          </button>
        )}
        {vocabulary.isPending && trimmed === "" && (
          <p className="px-2 py-1.5 text-sm text-muted-foreground">Loading labels…</p>
        )}
        {!vocabulary.isPending && matches.length === 0 && trimmed === "" && (
          <p className="px-2 py-1.5 text-sm text-muted-foreground">
            No labels yet — type a name to create one.
          </p>
        )}
        {matches.length === 0 && trimmed !== "" && exact && (
          <p className="px-2 py-1.5 text-sm text-muted-foreground">Already on this paper.</p>
        )}
      </div>
    </div>
  );
}

/**
 * The filter/highlight combobox: one label of the vocabulary, or "all" (cleared). Used by the
 * library filter, the search filter and the graph highlight, with the same URL state
 * (`label_id` / `label=<id>`).
 */
export function LabelCombobox({
  value,
  onChange,
  ariaLabel,
}: {
  /** The selected label id, or null for "all labels". */
  value: string | null;
  onChange: (labelId: string | null) => void;
  ariaLabel: string;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const vocabulary = useVocabulary();
  const items = vocabulary.data?.items;
  const matches = useMemo(() => filterLabels(items ?? [], query), [items, query]);
  const selected = items?.find((label) => label.id === value);

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) setQuery("");
      }}
    >
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="outline"
          size="xs"
          aria-label={ariaLabel}
          aria-pressed={value != null}
          className={value == null ? "text-muted-foreground" : undefined}
        >
          {selected?.name ?? "All labels"}
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-64 p-2" align="start">
        <Input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Search labels…"
          aria-label={`${ariaLabel} search`}
          className="mb-2 h-8"
        />
        <div className="flex max-h-60 flex-col overflow-auto">
          <button
            type="button"
            className="rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent"
            onClick={() => {
              onChange(null);
              setOpen(false);
              setQuery("");
            }}
          >
            All labels
          </button>
          {matches.map((label) => (
            <button
              key={label.id}
              type="button"
              className="flex items-center justify-between rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent"
              aria-current={label.id === value}
              onClick={() => {
                onChange(label.id);
                setOpen(false);
                setQuery("");
              }}
            >
              <span className="truncate">{label.name}</span>
              {(label.aliases ?? []).length > 0 && (
                <span className="ml-2 shrink-0 text-xs text-muted-foreground">
                  aka {(label.aliases ?? []).join(", ")}
                </span>
              )}
            </button>
          ))}
          {matches.length === 0 && query.trim() !== "" && (
            <p className="px-2 py-1.5 text-sm text-muted-foreground">No label matches.</p>
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}
