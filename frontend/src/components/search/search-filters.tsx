/**
 * The search page's filters (design §7; objective 4): the mode toggle (Hybrid / Text / Meaning),
 * the "include references" scope toggle, the primary type, pool → label (the same pools/labels
 * API and combobox the library filter uses), the year range, the status, and — when `cites` is
 * set — a removable "Citing: <title>" chip with a citation-type select.
 *
 * The component is controlled: it receives the URL search params (`SearchPageSearch`) and calls
 * `onChange` with the next state; the page writes it to the URL (push) and resets `page`.
 */

import { LabelCombobox } from "@/components/papers/label-picker";
import { useLabelPools } from "@/components/papers/use-paper-labels";
import {
  DEFAULT_PAPER_TYPES,
  paperTypeLabel,
} from "@/components/papers/paper-type-colors";
import {
  DEFAULT_CITATION_TYPES,
  citationTypeLabel,
} from "@/components/papers/citation-type-colors";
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
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  PAPER_STATUSES,
  SEARCH_MODES,
  type SearchMode,
  type SearchPageSearch,
} from "@/routes/search/search-params";
import { STATUS_LABELS } from "@/routes/library/library-filter-state";

const MODE_LABELS: Record<SearchMode, string> = {
  hybrid: "Hybrid",
  fulltext: "Text",
  semantic: "Meaning",
};

const ALL = "all";

export function SearchFilters({
  value,
  citesTitle,
  onChange,
}: {
  value: SearchPageSearch;
  /** Title of the `cites` paper (the page fetches it), for the removable chip. */
  citesTitle?: string | null;
  onChange: (next: SearchPageSearch) => void;
}) {
  const poolsQuery = useLabelPools();
  const activePools = (poolsQuery.data?.items ?? []).filter((pool) => pool.archived_at == null);
  const mode = value.mode ?? "hybrid";

  return (
    <div className="flex flex-wrap items-end gap-x-4 gap-y-3" data-testid="search-filters">
      <div className="flex flex-col gap-1.5">
        <Label id="search-mode-label">Mode</Label>
        <Tabs
          value={mode}
          onValueChange={(next) => onChange({ ...value, mode: next as SearchMode })}
        >
          <TabsList aria-labelledby="search-mode-label">
            {SEARCH_MODES.map((m) => (
              <TabsTrigger key={m} value={m}>
                {MODE_LABELS[m]}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
      </div>

      <div className="flex flex-col gap-1 pb-2">
        <div className="flex items-center gap-2">
          <input
            id="search-scope-all"
            type="checkbox"
            checked={value.scope === "all"}
            onChange={(event) =>
              onChange({ ...value, scope: event.target.checked ? "all" : "library" })
            }
            className="size-4 accent-primary"
          />
          <Label htmlFor="search-scope-all" className="cursor-pointer font-normal">
            Include references
          </Label>
        </div>
        <p className="pl-6 text-xs text-muted-foreground">
          Unexplored references are mostly titles only.
        </p>
      </div>

      <div className="flex flex-col gap-1.5">
        <Label id="search-type-label">Type</Label>
        <Select
          value={value.type ?? ALL}
          onValueChange={(next) => onChange({ ...value, type: next === ALL ? undefined : next })}
        >
          <SelectTrigger aria-labelledby="search-type-label" className="w-44">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All types</SelectItem>
            {DEFAULT_PAPER_TYPES.map((paperType) => (
              <SelectItem key={paperType.key} value={paperType.key}>
                {paperTypeLabel(paperType.key, paperType.name)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      <div className="flex flex-col gap-1.5">
        <Label id="search-pool-label">Pool</Label>
        <Select
          value={value.pool ?? ALL}
          onValueChange={(next) =>
            // Switching the pool resets the label (the combobox searches within a pool).
            onChange({ ...value, pool: next === ALL ? undefined : next, label: undefined })
          }
        >
          <SelectTrigger aria-labelledby="search-pool-label" className="w-40">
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
      </div>

      <div className="flex flex-col gap-1.5">
        <Label id="search-label-label">Label</Label>
        <div aria-labelledby="search-label-label">
          <LabelCombobox
            poolId={value.pool ?? null}
            value={value.label ?? null}
            onChange={(labelId) => onChange({ ...value, label: labelId ?? undefined })}
            ariaLabel="Filter by label"
          />
        </div>
      </div>

      <div className="flex flex-col gap-1.5">
        <Label id="search-status-label">Status</Label>
        <Select
          value={value.status ?? ALL}
          onValueChange={(next) =>
            onChange({ ...value, status: next === ALL ? undefined : (next as SearchPageSearch["status"]) })
          }
        >
          <SelectTrigger aria-labelledby="search-status-label" className="w-40">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ALL}>All statuses</SelectItem>
            {PAPER_STATUSES.map((status) => (
              <SelectItem key={status} value={status}>
                {STATUS_LABELS[status]}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      <div className="flex flex-col gap-1.5">
        <Label htmlFor="search-year-from">Year from</Label>
        <Input
          id="search-year-from"
          type="number"
          inputMode="numeric"
          value={value.yearFrom ?? ""}
          onChange={(event) => {
            const raw = event.target.value;
            const parsed = raw === "" ? undefined : Number.parseInt(raw, 10);
            onChange({ ...value, yearFrom: parsed != null && !Number.isNaN(parsed) ? parsed : undefined });
          }}
          placeholder="2016"
          className="w-24"
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="search-year-to">Year to</Label>
        <Input
          id="search-year-to"
          type="number"
          inputMode="numeric"
          value={value.yearTo ?? ""}
          onChange={(event) => {
            const raw = event.target.value;
            const parsed = raw === "" ? undefined : Number.parseInt(raw, 10);
            onChange({ ...value, yearTo: parsed != null && !Number.isNaN(parsed) ? parsed : undefined });
          }}
          placeholder="2026"
          className="w-24"
        />
      </div>

      {value.cites != null && (
        <div className="flex flex-col gap-1.5" data-testid="cites-filter">
          <Label id="search-cites-label">Citing</Label>
          <div className="flex items-center gap-2">
            <span
              className="inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs"
              data-testid="cites-chip"
            >
              Citing: {citesTitle ?? value.cites}
              <button
                type="button"
                aria-label="Remove the citing-paper filter"
                className="text-muted-foreground hover:text-foreground"
                onClick={() => onChange({ ...value, cites: undefined, citationType: undefined })}
              >
                ×
              </button>
            </span>
            <Select
              value={value.citationType ?? ALL}
              onValueChange={(next) =>
                onChange({ ...value, citationType: next === ALL ? undefined : next })
              }
            >
              <SelectTrigger aria-labelledby="search-cites-label" className="h-8 w-44 text-xs">
                <SelectValue placeholder="Any citation type" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={ALL}>Any citation type</SelectItem>
                {DEFAULT_CITATION_TYPES.map((key) => (
                  <SelectItem key={key} value={key}>
                    {citationTypeLabel(key)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </div>
      )}
    </div>
  );
}

/** A "Reset filters" button shown when any filter differs from the defaults. */
export function SearchFiltersReset({
  value,
  onChange,
}: {
  value: SearchPageSearch;
  onChange: (next: SearchPageSearch) => void;
}) {
  const hasFilters =
    value.mode != null ||
    value.scope === "all" ||
    value.type != null ||
    value.label != null ||
    value.pool != null ||
    value.yearFrom != null ||
    value.yearTo != null ||
    value.status != null ||
    value.cites != null ||
    value.citationType != null;
  if (!hasFilters) return null;
  return (
    <Button variant="ghost" onClick={() => onChange({ q: value.q })}>
      Reset filters
    </Button>
  );
}
