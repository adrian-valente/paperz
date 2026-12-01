/**
 * Label pickers (design §4.5, §9.5; T30 contract): searchable selectors over a pool's labels,
 * matching names **and aliases** (a renamed/merged label still resolves, §9.5).
 *
 * - {@link PoolLabelPicker} is the paper page's per-pool "Add label" control: pick an existing
 *   label of the pool or create a new one (``pool_id`` + ``name``), which the parent sends as
 *   `POST /papers/{id}/labels`.
 * - {@link LabelCombobox} is the filter/highlight control (library, graph): pick one label of
 *   the selected pool or clear back to "all".
 *
 * Both fetch `GET /api/v1/label-pools/{pool_id}/labels` via `usePoolLabels`.
 */

import { useMemo, useState } from "react";

import { labelExactMatch, labelMatches } from "@/components/papers/label-utils";
import {
  usePoolLabels,
  type LabelOut,
  type LabelPoolOut,
  type PaperLabelAddRequest,
} from "@/components/papers/use-paper-labels";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

function filterLabels(
  labels: readonly LabelOut[],
  query: string,
  excludeLabelIds?: ReadonlySet<string>,
): LabelOut[] {
  return labels.filter(
    (label) =>
      label.merged_into == null &&
      !excludeLabelIds?.has(label.id) &&
      labelMatches(label, query),
  );
}

/**
 * The paper page's per-pool picker: lists the pool's labels (search over names + aliases,
 * excluding labels the paper already carries) and offers to create the searched name as a new
 * label. `onAdd` receives the `POST /papers/{id}/labels` body either way.
 */
export function PoolLabelPicker({
  pool,
  excludeLabelIds,
  onAdd,
  disabled,
}: {
  pool: LabelPoolOut;
  /** Label ids the paper already carries in this pool (hidden from the list). */
  excludeLabelIds?: ReadonlySet<string>;
  onAdd: (request: PaperLabelAddRequest) => void;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const labelsQuery = usePoolLabels(open ? pool.id : null);
  const items = labelsQuery.data?.items;
  const matches = useMemo(
    () => filterLabels(items ?? [], query, excludeLabelIds),
    [items, query, excludeLabelIds],
  );
  const trimmed = query.trim();
  const exact = (items ?? []).some((label) => labelExactMatch(label, trimmed));

  const choose = (request: PaperLabelAddRequest) => {
    onAdd(request);
    setOpen(false);
    setQuery("");
  };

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
          disabled={disabled}
          aria-label={`Add label in ${pool.name}`}
        >
          + Add label
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-72 p-2" align="start">
        <Input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={`Search labels in ${pool.name}…`}
          aria-label={`Search labels in ${pool.name}`}
          className="mb-2 h-8"
        />
        <div className="flex max-h-60 flex-col overflow-auto">
          {matches.map((label) => (
            <button
              key={label.id}
              type="button"
              className="flex items-center justify-between rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent"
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
              className="rounded-sm px-2 py-1.5 text-left text-sm text-primary hover:bg-accent"
              onClick={() => choose({ pool_id: pool.id, name: trimmed })}
            >
              Create “{trimmed}”
            </button>
          )}
          {matches.length === 0 && trimmed === "" && (
            <p className="px-2 py-1.5 text-sm text-muted-foreground">
              No labels in this pool yet — type a name to create one.
            </p>
          )}
          {matches.length === 0 && trimmed !== "" && exact && (
            <p className="px-2 py-1.5 text-sm text-muted-foreground">Already on this paper.</p>
          )}
        </div>
      </PopoverContent>
    </Popover>
  );
}

/**
 * The filter/highlight combobox: one label of the selected pool, or "all" (cleared). The pool
 * itself is chosen by the caller's pool select; this combobox searches within it.
 */
export function LabelCombobox({
  poolId,
  value,
  onChange,
  ariaLabel,
}: {
  /** The selected pool; the combobox is disabled without one. */
  poolId: string | null;
  /** The selected label id, or null for "all labels". */
  value: string | null;
  onChange: (labelId: string | null) => void;
  ariaLabel: string;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const labelsQuery = usePoolLabels(poolId);
  const items = labelsQuery.data?.items;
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
          disabled={poolId == null}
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
