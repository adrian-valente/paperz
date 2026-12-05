/**
 * R4: the Library's label filter combobox — one label of **any active pool** (no pool select
 * anymore), with the pool name shown next to each label. Searching matches the label's name
 * **and aliases** (design §9.5), via the shared :func:`labelMatches`. The selected filter is
 * sent to `GET /api/v1/papers` as `label_id`.
 */

import { useMemo, useState } from "react";

import { labelMatches } from "@/components/papers/label-utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { LABEL_FILTER_ALL } from "@/routes/library/library-filter-state";
import { useAllPoolLabels } from "@/routes/library/use-all-pool-labels";

export function LibraryLabelCombobox({
  value,
  onChange,
}: {
  /** The selected label id, or `LABEL_FILTER_ALL` for "all labels". */
  value: string;
  onChange: (labelId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const labelsQuery = useAllPoolLabels();
  const entries = useMemo(() => labelsQuery.data ?? [], [labelsQuery.data]);
  const matches = useMemo(
    () => entries.filter((entry) => labelMatches(entry.label, query)),
    [entries, query],
  );
  const selected = entries.find((entry) => entry.label.id === value);

  const choose = (labelId: string) => {
    onChange(labelId);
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
          aria-label="Filter by label"
          aria-pressed={value !== LABEL_FILTER_ALL}
          className={value === LABEL_FILTER_ALL ? "text-muted-foreground" : undefined}
        >
          {selected != null ? selected.label.name : "All labels"}
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-72 p-2" align="start">
        <Input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Search labels in all pools…"
          aria-label="Filter by label search"
          className="mb-2 h-8"
        />
        <div className="flex max-h-60 flex-col overflow-auto">
          <button
            type="button"
            className="rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent"
            onClick={() => choose(LABEL_FILTER_ALL)}
          >
            All labels
          </button>
          {matches.map(({ label, pool }) => (
            <button
              key={label.id}
              type="button"
              className="flex items-center justify-between gap-2 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent"
              aria-current={label.id === value ? "true" : undefined}
              onClick={() => choose(label.id)}
            >
              <span className="truncate">{label.name}</span>
              <span className="ml-2 shrink-0 text-xs text-muted-foreground">
                {pool.name}
                {(label.aliases ?? []).length > 0 && ` · aka ${(label.aliases ?? []).join(", ")}`}
              </span>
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
