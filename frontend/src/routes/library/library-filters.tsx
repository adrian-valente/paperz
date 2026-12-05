/**
 * Library filters (objective 8 + sprint 2 + sprint 3 / T36, R4): the free-form search box
 * ("Search": title, author, year, label), Origin, Type, the Label combobox over every active
 * pool's labels, and the year range. The backend applies the filters server-side.
 *
 * R4 removed the Status select, the "Needs PDF only" and "Show unexplored references"
 * checkboxes and the Pool select — the API's `status` / `pool_id` / `show_unexplored`
 * parameters stay (other callers use them), but the Library view no longer sends them, and the
 * API's default scope (resolved papers only) applies.
 */

import { LibraryLabelCombobox } from "@/routes/library/library-label-combobox";
import { DEFAULT_PAPER_TYPES, paperTypeLabel } from "@/components/papers/paper-type-colors";
import {
  INITIAL_FILTERS,
  TYPE_FILTER_ALL,
  TYPE_FILTER_UNANALYZED,
  type LibraryFilterState,
  type SeedFilter,
} from "@/routes/library/library-filter-state";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

export function LibraryFilters({
  value,
  onChange,
}: {
  value: LibraryFilterState;
  onChange: (next: LibraryFilterState) => void;
}) {
  return (
    <div className="flex flex-wrap items-end gap-x-4 gap-y-3">
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="library-search">Search</Label>
        <Input
          id="library-search"
          aria-label="Library search"
          value={value.q}
          onChange={(event) => onChange({ ...value, q: event.target.value })}
          placeholder="Title, author, year, label…"
          className="w-64"
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label id="library-seed-label">Origin</Label>
        <Select
          value={value.seed}
          onValueChange={(next) => onChange({ ...value, seed: next as SeedFilter })}
        >
          <SelectTrigger aria-labelledby="library-seed-label" className="w-36">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All papers</SelectItem>
            <SelectItem value="seed">Seeds (added by you)</SelectItem>
            <SelectItem value="explored">Explored references</SelectItem>
          </SelectContent>
        </Select>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label id="library-label-label">Label</Label>
        <div aria-labelledby="library-label-label">
          <LibraryLabelCombobox
            value={value.labelId}
            onChange={(labelId) => onChange({ ...value, labelId })}
          />
        </div>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label id="library-type-label">Type</Label>
        <Select
          value={value.type}
          onValueChange={(next) => onChange({ ...value, type: next })}
        >
          <SelectTrigger aria-labelledby="library-type-label" className="w-44">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={TYPE_FILTER_ALL}>All types</SelectItem>
            <SelectItem value={TYPE_FILTER_UNANALYZED}>Not classified</SelectItem>
            {DEFAULT_PAPER_TYPES.map((paperType) => (
              <SelectItem key={paperType.key} value={paperType.key}>
                {paperTypeLabel(paperType.key, paperType.name)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="library-year-from">Year from</Label>
        <Input
          id="library-year-from"
          type="number"
          inputMode="numeric"
          value={value.yearFrom}
          onChange={(event) => onChange({ ...value, yearFrom: event.target.value })}
          placeholder="2016"
          className="w-24"
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="library-year-to">Year to</Label>
        <Input
          id="library-year-to"
          type="number"
          inputMode="numeric"
          value={value.yearTo}
          onChange={(event) => onChange({ ...value, yearTo: event.target.value })}
          placeholder="2026"
          className="w-24"
        />
      </div>
      <Button variant="ghost" onClick={() => onChange(INITIAL_FILTERS)}>
        Reset filters
      </Button>
    </div>
  );
}
