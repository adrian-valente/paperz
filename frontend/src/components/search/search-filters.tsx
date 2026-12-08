/**
 * Refine (A8, slide 07): the search mode, the scope and every filter folded into one panel under
 * the query. Match: Hybrid / Text / Meaning. Scope: "Include references beyond your library".
 * Filters: Type, Label (pool → label, the same pools/labels API and combobox the library uses),
 * Year (from / to) and Status, as pills that turn green when active. Also the "Citing: <title>"
 * pill (from the paper page's "Search papers citing this"), removable, with its citation type.
 *
 * Controlled: they receive the URL search params (`SearchPageSearch`) and call `onChange` with the
 * next state; the page writes it to the URL (push) and resets `page`.
 */

import { useId, useState, type ReactNode } from "react";
import { Check } from "lucide-react";
import { Switch } from "radix-ui";

import { FilterPill } from "@/components/primitives/filter-pill";
import { SegmentedControl } from "@/components/primitives/segmented-control";
import { shortPaperTypeLabel } from "@/components/primitives/paper-type-tokens";
import { TypeTag } from "@/components/primitives/type-tag";
import { LabelCombobox } from "@/components/papers/label-picker";
import { DEFAULT_PAPER_TYPES } from "@/components/papers/paper-type-colors";
import { useLabelPools, usePoolLabels } from "@/components/papers/use-paper-labels";
import { DEFAULT_CITATION_TYPES, citationTypeLabel } from "@/graph/citation-type-colors";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { cn } from "@/lib/utils";
import {
  PAPER_STATUSES,
  SEARCH_MODES,
  SEARCH_MODE_LABELS,
  SEARCH_STATUS_LABELS,
  type SearchPageSearch,
} from "@/routes/search/search-params";
import { hasRefinements, yearRangeText } from "@/routes/search/search-summary";

const ALL = "all";

type Change = (next: SearchPageSearch) => void;

/** One choice of a pill's picker: a row with a check when chosen. */
function Choice({
  selected,
  onSelect,
  children,
}: {
  selected: boolean;
  onSelect: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onSelect}
      className={cn(
        "flex h-8 w-full items-center justify-between gap-3 rounded-sm px-2 text-left text-sm text-ink outline-none",
        "hover:bg-surface-2 focus-visible:bg-surface-2",
      )}
    >
      <span className="min-w-0 truncate">{children}</span>
      {selected && <Check aria-hidden className="size-3.5 shrink-0 text-accent-text" />}
    </button>
  );
}

function TypeFilter({ value, onChange }: { value: SearchPageSearch; onChange: Change }) {
  const [open, setOpen] = useState(false);
  const active = DEFAULT_PAPER_TYPES.find((type) => type.key === value.type);
  const choose = (type: string | undefined) => {
    onChange({ ...value, type });
    setOpen(false);
  };
  return (
    <FilterPill
      label="Type"
      value={value.type != null ? (active != null ? shortPaperTypeLabel(active.key, active.name) : value.type) : undefined}
      onClear={() => onChange({ ...value, type: undefined })}
      open={open}
      onOpenChange={setOpen}
    >
      <div role="group" aria-label="Paper type">
        <Choice selected={value.type == null} onSelect={() => choose(undefined)}>
          All types
        </Choice>
        {DEFAULT_PAPER_TYPES.map((type) => (
          <Choice key={type.key} selected={value.type === type.key} onSelect={() => choose(type.key)}>
            <TypeTag type={{ key: type.key, name: type.name }} full className="text-sm text-ink" />
          </Choice>
        ))}
      </div>
    </FilterPill>
  );
}

function StatusFilter({ value, onChange }: { value: SearchPageSearch; onChange: Change }) {
  const [open, setOpen] = useState(false);
  const choose = (status: SearchPageSearch["status"]) => {
    onChange({ ...value, status });
    setOpen(false);
  };
  return (
    <FilterPill
      label="Status"
      value={value.status != null ? SEARCH_STATUS_LABELS[value.status] : undefined}
      onClear={() => onChange({ ...value, status: undefined })}
      open={open}
      onOpenChange={setOpen}
    >
      <div role="group" aria-label="Paper status">
        <Choice selected={value.status == null} onSelect={() => choose(undefined)}>
          All statuses
        </Choice>
        {PAPER_STATUSES.map((status) => (
          <Choice key={status} selected={value.status === status} onSelect={() => choose(status)}>
            {SEARCH_STATUS_LABELS[status]}
          </Choice>
        ))}
      </div>
    </FilterPill>
  );
}

function LabelFilter({ value, onChange }: { value: SearchPageSearch; onChange: Change }) {
  const poolsQuery = useLabelPools();
  const activePools = (poolsQuery.data?.items ?? []).filter((pool) => pool.archived_at == null);
  const labelsQuery = usePoolLabels(value.pool ?? null);
  const labelName = labelsQuery.data?.items.find((label) => label.id === value.label)?.name;
  const poolName = activePools.find((pool) => pool.id === value.pool)?.name;
  const active = value.label != null ? (labelName ?? "selected") : value.pool != null ? `any in ${poolName ?? "pool"}` : undefined;
  return (
    <FilterPill
      label="Label"
      value={active}
      onClear={() => onChange({ ...value, pool: undefined, label: undefined })}
      popoverClassName="p-3"
    >
      <div className="flex w-64 flex-col gap-2.5">
        <p className="caps">Pool, then label</p>
        <div className="flex items-center gap-2">
          <Select
            value={value.pool ?? ALL}
            onValueChange={(next) =>
              // Switching the pool resets the label (the combobox searches within a pool).
              onChange({ ...value, pool: next === ALL ? undefined : next, label: undefined })
            }
          >
            <SelectTrigger aria-label="Pool" className="h-8 w-32 text-xs">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={ALL}>All pools</SelectItem>
              {activePools.map((pool) => (
                <SelectItem key={pool.id} value={pool.id}>
                  {pool.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <LabelCombobox
            poolId={value.pool ?? null}
            value={value.label ?? null}
            onChange={(labelId) => onChange({ ...value, label: labelId ?? undefined })}
            ariaLabel="Filter by label"
          />
        </div>
      </div>
    </FilterPill>
  );
}

function YearFilter({ value, onChange }: { value: SearchPageSearch; onChange: Change }) {
  const fromId = useId();
  const toId = useId();
  const parse = (raw: string): number | undefined => {
    const parsed = raw === "" ? undefined : Number.parseInt(raw, 10);
    return parsed != null && !Number.isNaN(parsed) && parsed >= 0 ? parsed : undefined;
  };
  const active = value.yearFrom != null || value.yearTo != null;
  return (
    <FilterPill
      label="Year"
      value={active ? yearRangeText(value.yearFrom, value.yearTo) : undefined}
      onClear={() => onChange({ ...value, yearFrom: undefined, yearTo: undefined })}
      popoverClassName="p-3"
    >
      <div className="flex items-end gap-3">
        <div className="flex flex-col gap-1">
          <label htmlFor={fromId} className="text-xs text-ink-2">
            Year from
          </label>
          <Input
            id={fromId}
            type="number"
            inputMode="numeric"
            value={value.yearFrom ?? ""}
            onChange={(event) => onChange({ ...value, yearFrom: parse(event.target.value) })}
            placeholder="2016"
            className="h-8 w-24"
          />
        </div>
        <div className="flex flex-col gap-1">
          <label htmlFor={toId} className="text-xs text-ink-2">
            Year to
          </label>
          <Input
            id={toId}
            type="number"
            inputMode="numeric"
            value={value.yearTo ?? ""}
            onChange={(event) => onChange({ ...value, yearTo: parse(event.target.value) })}
            placeholder="2026"
            className="h-8 w-24"
          />
        </div>
      </div>
    </FilterPill>
  );
}

/** The Refine panel: Match, Scope, Filters (and Reset when anything is refined). */
export function SearchFilters({ value, onChange }: { value: SearchPageSearch; onChange: Change }) {
  const scopeId = useId();
  const mode = value.mode ?? "hybrid";
  return (
    <div
      data-testid="search-filters"
      className="grid grid-cols-[84px_minmax(0,1fr)] items-center gap-y-3 rounded-lg bg-surface px-4 py-3.5 text-sm shadow-xs"
    >
      <span className="caps">Match</span>
      <div>
        <SegmentedControl
          aria-label="Match"
          value={mode}
          onValueChange={(next) => onChange({ ...value, mode: next })}
          options={SEARCH_MODES.map((option) => ({ value: option, label: SEARCH_MODE_LABELS[option] }))}
        />
      </div>

      <span className="caps">Scope</span>
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <Switch.Root
          id={scopeId}
          checked={value.scope === "all"}
          onCheckedChange={(checked) => onChange({ ...value, scope: checked ? "all" : "library" })}
          className={cn(
            "relative inline-flex h-4 w-7 shrink-0 items-center rounded-full bg-surface-sunk outline-none transition-colors duration-(--duration-fast)",
            "focus-visible:ring-2 focus-visible:ring-ring/60 data-[state=checked]:bg-primary",
          )}
        >
          <Switch.Thumb
            className={cn(
              "block size-3 translate-x-0.5 rounded-full bg-ink-3 shadow-xs transition-transform duration-(--duration-fast)",
              "data-[state=checked]:translate-x-[14px] data-[state=checked]:bg-white",
            )}
          />
        </Switch.Root>
        <label htmlFor={scopeId} className="cursor-pointer text-ink">
          Include references beyond your library
        </label>
        <span className="text-xs text-ink-2">Unexplored references are mostly titles only.</span>
      </div>

      <span className="caps">Filters</span>
      <div className="flex flex-wrap items-center gap-2">
        <TypeFilter value={value} onChange={onChange} />
        <LabelFilter value={value} onChange={onChange} />
        <YearFilter value={value} onChange={onChange} />
        <StatusFilter value={value} onChange={onChange} />
        <span className="text-xs text-ink-2">Syntax: "phrase" -term or prefix*</span>
      </div>

      {hasRefinements(value) && (
        <>
          <span />
          <div>
            <Button variant="ghost" size="sm" className="-ml-2 text-ink-2" onClick={() => onChange({ q: value.q })}>
              Reset filters
            </Button>
          </div>
        </>
      )}
    </div>
  );
}

/** The "Citing: <title>" pill of the summary line, removable, with the citation type to match. */
export function CitesFilter({
  value,
  citesTitle,
  onChange,
}: {
  value: SearchPageSearch;
  /** Title of the `cites` paper (the page fetches it). */
  citesTitle?: string | null;
  onChange: Change;
}) {
  const [open, setOpen] = useState(false);
  if (value.cites == null) return null;
  const title = citesTitle ?? value.cites;
  const choose = (citationType: string | undefined) => {
    onChange({ ...value, citationType });
    setOpen(false);
  };
  return (
    <span data-testid="cites-chip" className="inline-flex max-w-full min-w-0">
      <FilterPill
        label="Citing"
        value={
          <>
            <span className="inline-block max-w-[16rem] truncate align-bottom">{title}</span>
            {value.citationType != null && ` · ${citationTypeLabel(value.citationType)}`}
          </>
        }
        onClear={() => onChange({ ...value, cites: undefined, citationType: undefined })}
        open={open}
        onOpenChange={setOpen}
      >
        <div role="group" aria-label="Citation type">
          <p className="caps px-2 pt-1 pb-1.5">Cited as</p>
          <Choice selected={value.citationType == null} onSelect={() => choose(undefined)}>
            Any citation type
          </Choice>
          {DEFAULT_CITATION_TYPES.map((type) => (
            <Choice key={type.key} selected={value.citationType === type.key} onSelect={() => choose(type.key)}>
              {type.label}
            </Choice>
          ))}
        </div>
      </FilterPill>
    </span>
  );
}
