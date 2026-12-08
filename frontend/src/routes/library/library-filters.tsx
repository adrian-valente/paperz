/**
 * The library's filter bar (slides 02, 03): the free-form filter ("Filter this list", still
 * named "Library search" as in R4: title, author, year, label — sent as `q`), then the pills
 * Type, Label, Origin and Year,
 * and the sort menu at the right. An active filter is a green removable pill; every value lives
 * in the URL (`type`, `label_id`, `seed`, `year_from`, `year_to`, `q`). On a narrow window the
 * bar stays one line and scrolls sideways.
 *
 * Follow-up F1: Origin always shows its value. "Origin: Seeds" is the default (green, no ×);
 * Explored or All papers show a × that returns to the seeds.
 *
 * R4 removed the Status select, the "Needs PDF only" and "Show unexplored references"
 * checkboxes and the Pool select; Needs PDF is its own page.
 */

import { ArrowDownUp, Search } from "lucide-react";
import { useId, useState, type FormEvent } from "react";

import { DEFAULT_PAPER_TYPES } from "@/components/papers/paper-type-colors";
import { FilterPill } from "@/components/primitives/filter-pill";
import { shortPaperTypeLabel } from "@/components/primitives/paper-type-tokens";
import { TypeTag } from "@/components/primitives/type-tag";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { LabelFilterPicker } from "@/routes/library/library-label-combobox";
import {
  DEFAULT_SEED,
  LABEL_FILTER_ALL,
  LIBRARY_SORTS,
  ORIGIN_LABELS,
  parseYear,
  TYPE_FILTER_ALL,
  TYPE_FILTER_UNANALYZED,
  yearRangeLabel,
  type LibraryFilterState,
  type LibrarySort,
  type SeedFilter,
} from "@/routes/library/library-filter-state";
import { PillListbox, type PillOption } from "@/routes/library/pill-listbox";
import { cn } from "@/lib/utils";

const TYPE_OPTIONS: PillOption[] = [
  ...DEFAULT_PAPER_TYPES.map((paperType) => ({
    value: paperType.key,
    label: <TypeTag type={paperType} full className="text-[13.5px] text-inherit" />,
  })),
  {
    value: TYPE_FILTER_UNANALYZED,
    label: <TypeTag type={null} className="text-[13.5px] text-inherit" />,
  },
];

const ORIGIN_OPTIONS: PillOption[] = [
  { value: "seed", label: ORIGIN_LABELS.seed, hint: "added by you" },
  { value: "explored", label: ORIGIN_LABELS.explored, hint: "found in references" },
  { value: "all", label: ORIGIN_LABELS.all, hint: "seeds and explored" },
];

/** The Type pill's value: the short type word, or "Not classified". */
function typeValueLabel(type: string): string | undefined {
  if (type === TYPE_FILTER_ALL) return undefined;
  if (type === TYPE_FILTER_UNANALYZED) return "Not classified";
  const known = DEFAULT_PAPER_TYPES.find((paperType) => paperType.key === type);
  return shortPaperTypeLabel(type, known?.name);
}

export interface LibraryFilterBarProps {
  value: LibraryFilterState;
  /** A pill or sort change (written to the URL at once). */
  onChange: (next: LibraryFilterState) => void;
  /** The free-form field's text, as typed (written to the URL after a pause). */
  query: string;
  onQueryChange: (query: string) => void;
  /** The filtered label's name, once known. */
  labelName: string | null;
}

export function LibraryFilterBar({ value, onChange, query, onQueryChange, labelName }: LibraryFilterBarProps) {
  const [open, setOpen] = useState<"type" | "label" | "origin" | "year" | null>(null);
  const openChange = (pill: NonNullable<typeof open>) => (next: boolean) => setOpen(next ? pill : null);
  const apply = (next: LibraryFilterState) => {
    setOpen(null);
    onChange(next);
  };

  const typeLabel = typeValueLabel(value.type);
  const labelActive = value.labelId !== LABEL_FILTER_ALL;
  const years = yearRangeLabel(value.yearFrom, value.yearTo);
  const originDefault = value.seed === DEFAULT_SEED;

  return (
    <div
      role="group"
      aria-label="Filters"
      className="-mx-1 flex items-center gap-2 overflow-x-auto px-1 py-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
    >
      <label className="flex h-[30px] w-[200px] shrink-0 items-center gap-2 rounded-full bg-surface-2 px-2.5 text-ink-2 focus-within:ring-2 focus-within:ring-ring/60 max-[900px]:w-[168px]">
        <Search aria-hidden className="size-3.5 shrink-0" />
        <input
          type="search"
          aria-label="Library search"
          value={query}
          onChange={(event) => onQueryChange(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Escape" && query !== "") {
              event.preventDefault();
              onQueryChange("");
            }
          }}
          placeholder="Filter this list"
          className="h-full min-w-0 flex-1 bg-transparent text-sm text-ink outline-none placeholder:text-ink-2 [&::-webkit-search-cancel-button]:hidden"
        />
      </label>

      <FilterPill
        label="Type"
        value={typeLabel}
        onClear={() => onChange({ ...value, type: TYPE_FILTER_ALL })}
        open={open === "type"}
        onOpenChange={openChange("type")}
      >
        <PillListbox
          label="Type"
          options={TYPE_OPTIONS}
          value={value.type === TYPE_FILTER_ALL ? null : value.type}
          onSelect={(type) => apply({ ...value, type })}
        />
      </FilterPill>

      <FilterPill
        label="Label"
        value={labelActive ? (labelName ?? "…") : undefined}
        onClear={() => onChange({ ...value, labelId: LABEL_FILTER_ALL })}
        open={open === "label"}
        onOpenChange={openChange("label")}
        popoverClassName="p-2"
      >
        <LabelFilterPicker
          value={labelActive ? value.labelId : null}
          origin={value.seed}
          onSelect={(labelId) => apply({ ...value, labelId })}
        />
      </FilterPill>

      {/* Always valued; the default (Seeds) has no × — the pill's own right padding stands in. */}
      <FilterPill
        label="Origin"
        value={ORIGIN_LABELS[value.seed]}
        onClear={originDefault ? undefined : () => onChange({ ...value, seed: DEFAULT_SEED })}
        open={open === "origin"}
        onOpenChange={openChange("origin")}
        className={originDefault ? "pr-2" : undefined}
      >
        <PillListbox
          label="Origin"
          options={ORIGIN_OPTIONS}
          value={value.seed}
          onSelect={(seed) => apply({ ...value, seed: seed as SeedFilter })}
        />
      </FilterPill>

      <FilterPill
        label="Year"
        value={years ?? undefined}
        onClear={() => onChange({ ...value, yearFrom: "", yearTo: "" })}
        open={open === "year"}
        onOpenChange={openChange("year")}
        popoverClassName="p-3"
      >
        <YearRangeForm
          yearFrom={value.yearFrom}
          yearTo={value.yearTo}
          onApply={(yearFrom, yearTo) => apply({ ...value, yearFrom, yearTo })}
        />
      </FilterPill>

      <span className="min-w-2 flex-1" />
      <SortMenu value={value.sort} onChange={(sort) => onChange({ ...value, sort })} />
    </div>
  );
}

/** The Year pill's form: from / to (either may stay empty), applied with Enter or Apply. */
function YearRangeForm({
  yearFrom,
  yearTo,
  onApply,
}: {
  yearFrom: string;
  yearTo: string;
  onApply: (yearFrom: string, yearTo: string) => void;
}) {
  const id = useId();
  const [from, setFrom] = useState(parseYear(yearFrom) === undefined ? "" : yearFrom.trim());
  const [to, setTo] = useState(parseYear(yearTo) === undefined ? "" : yearTo.trim());
  const fromValid = from.trim() === "" || parseYear(from) !== undefined;
  const toValid = to.trim() === "" || parseYear(to) !== undefined;
  const valid = fromValid && toValid;

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!valid) return;
    const low = parseYear(from);
    const high = parseYear(to);
    // A reversed range is read as the range the user meant.
    if (low !== undefined && high !== undefined && low > high) onApply(String(high), String(low));
    else onApply(low === undefined ? "" : String(low), high === undefined ? "" : String(high));
  };

  const field =
    "h-8 w-[76px] rounded-sm bg-surface-2 px-2.5 text-sm text-ink tabular-nums outline-none placeholder:text-ink-3 focus-visible:ring-2 focus-visible:ring-ring/60 aria-[invalid=true]:ring-2 aria-[invalid=true]:ring-danger/60";

  return (
    <form onSubmit={submit} className="flex w-[244px] flex-col gap-2.5" aria-label="Year range">
      <div className="flex items-end gap-2">
        <div className="flex flex-col gap-1">
          <label htmlFor={`${id}-from`} className="caps">
            From
          </label>
          <input
            id={`${id}-from`}
            inputMode="numeric"
            maxLength={4}
            autoComplete="off"
            placeholder="2016"
            value={from}
            aria-invalid={!fromValid}
            onChange={(event) => setFrom(event.target.value.replace(/\D/g, ""))}
            className={field}
          />
        </div>
        <span aria-hidden className="pb-1.5 text-ink-3">
          –
        </span>
        <div className="flex flex-col gap-1">
          <label htmlFor={`${id}-to`} className="caps">
            To
          </label>
          <input
            id={`${id}-to`}
            inputMode="numeric"
            maxLength={4}
            autoComplete="off"
            placeholder="2026"
            value={to}
            aria-invalid={!toValid}
            onChange={(event) => setTo(event.target.value.replace(/\D/g, ""))}
            className={field}
          />
        </div>
        <Button type="submit" size="sm" disabled={!valid} className="ml-auto h-8">
          Apply
        </Button>
      </div>
      <p className={cn("text-xs", valid ? "text-ink-2" : "text-danger")}>
        {valid ? "Leave a side empty for an open range." : "A year between 1000 and 3000."}
      </p>
    </form>
  );
}

/** The sort menu: the orders the API supports (see `LIBRARY_SORTS`). */
function SortMenu({ value, onChange }: { value: LibrarySort; onChange: (sort: LibrarySort) => void }) {
  const current = LIBRARY_SORTS.find((sort) => sort.value === value) ?? LIBRARY_SORTS[0];
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        aria-label={`Sort: ${current?.label ?? ""}`}
        className="inline-flex h-[30px] shrink-0 items-center gap-1.5 rounded-full px-2.5 text-sm whitespace-nowrap text-ink-2 outline-none transition-colors duration-(--duration-fast) hover:bg-surface-2 hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60 data-[state=open]:bg-surface-2 [&_svg]:size-3.5 [&_svg]:text-ink-3"
      >
        <ArrowDownUp aria-hidden />
        {/* In the narrow window the icon alone keeps the filter row on screen. */}
        <span className="max-[899px]:hidden">{current?.label}</span>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-64">
        <DropdownMenuLabel className="caps">Sort by</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={value} onValueChange={(next) => onChange(next as LibrarySort)}>
          {LIBRARY_SORTS.map((sort) => (
            <DropdownMenuRadioItem key={sort.value} value={sort.value} className="flex-col items-start gap-0.5">
              <span className="text-[13.5px] text-ink">{sort.label}</span>
              <span className="text-xs text-ink-2">{sort.description}</span>
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
