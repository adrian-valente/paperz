/**
 * Library filters (objective 8 + sprint 2): status, needs-PDF, seed vs. explored, year range,
 * title search, the "Show unexplored references" toggle (T26: beyond-max-depth stubs that were
 * never processed are hidden by default) and the paper-type filter (T23: client-side over the
 * loaded pages — the list endpoint has no type parameter). The backend applies the other filters
 * (ILIKE title search, cursor pagination).
 */

import type { PaperStatus } from "@/components/papers/use-papers";
import { DEFAULT_PAPER_TYPES, paperTypeLabel } from "@/components/papers/paper-type-colors";
import {
  INITIAL_FILTERS,
  STATUS_LABELS,
  STATUS_OPTIONS_LIST,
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
        <Label htmlFor="library-search">Title search</Label>
        <Input
          id="library-search"
          value={value.q}
          onChange={(event) => onChange({ ...value, q: event.target.value })}
          placeholder="Title contains…"
          className="w-56"
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label id="library-status-label">Status</Label>
        <Select
          value={value.needsPdf ? "needs_pdf" : value.status}
          onValueChange={(next) => onChange({ ...value, status: next as PaperStatus | "all" })}
          disabled={value.needsPdf}
        >
          <SelectTrigger aria-labelledby="library-status-label" className="w-40">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All statuses</SelectItem>
            {STATUS_OPTIONS_LIST.map((status) => (
              <SelectItem key={status} value={status}>
                {STATUS_LABELS[status]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="flex items-center gap-2 pb-2">
        <input
          id="library-needs-pdf"
          type="checkbox"
          checked={value.needsPdf}
          onChange={(event) => onChange({ ...value, needsPdf: event.target.checked })}
          className="size-4 accent-primary"
        />
        <Label htmlFor="library-needs-pdf" className="cursor-pointer font-normal">
          Needs PDF only
        </Label>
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
      <div className="flex items-center gap-2 pb-2">
        <input
          id="library-show-unexplored"
          type="checkbox"
          checked={value.showUnexplored}
          onChange={(event) => onChange({ ...value, showUnexplored: event.target.checked })}
          className="size-4 accent-primary"
        />
        <Label htmlFor="library-show-unexplored" className="cursor-pointer font-normal">
          Show unexplored references
        </Label>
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
