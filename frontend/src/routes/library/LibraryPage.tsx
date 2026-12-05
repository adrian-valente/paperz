/**
 * Library page (`/library`, objective 8 + sprint 3 / T36, R4): the add-paper dialog, the
 * filters (the free-form search, origin, label across all pools, type, year range) and the
 * cursor-paginated table. The search is debounced so each keystroke does not fire a request.
 *
 * The filter state round-trips through the URL search params (`/library?label_id=…&type=…`)
 * so a filtered view is linkable; only non-default values are serialized. The library route has
 * no `validateSearch` in the frozen route table, so the search is read loosely and written
 * through `navigate`.
 *
 * R4: the list shows the resolved papers only (the API's default scope); the removed controls
 * (status, needs-PDF, unexplored, pool) are gone and their old URL params are ignored.
 */

import { useEffect, useMemo, useState } from "react";
import { useNavigate, useSearch } from "@tanstack/react-router";

import { AddPaperDialog } from "@/components/papers/add-paper-dialog";
import { LibraryFilters } from "@/routes/library/library-filters";
import {
  filtersToSearch,
  searchToFilters,
  toLibraryFilters,
  type LibraryFilterState,
} from "@/routes/library/library-filter-state";
import { LibraryTable } from "@/routes/library/library-table";

/** Debounce for the search box, in ms. */
const SEARCH_DEBOUNCE_MS = 300;

export function LibraryPage() {
  const search = useSearch({ strict: false }) as Record<string, unknown>;
  const navigate = useNavigate();
  const [filterState, setFilterStateRaw] = useState<LibraryFilterState>(() =>
    searchToFilters(search),
  );
  const [debouncedQ, setDebouncedQ] = useState(filterState.q);

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQ(filterState.q), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [filterState.q]);

  const setFilterState = (next: LibraryFilterState) => {
    setFilterStateRaw(next);
    // Round-trip the filters through the URL (replace, so typing does not spam the history).
    void navigate({ to: "/library", search: filtersToSearch(next), replace: true });
  };

  const filters = useMemo(
    () => toLibraryFilters({ ...filterState, q: debouncedQ }),
    [filterState, debouncedQ],
  );

  return (
    <section className="flex flex-col gap-4">
      <header className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Library</h1>
          <p className="text-sm text-muted-foreground">
            Your resolved papers — seeds and explored references that finished resolving.
          </p>
        </div>
        <AddPaperDialog />
      </header>
      <LibraryFilters value={filterState} onChange={setFilterState} />
      <LibraryTable filters={filters} typeFilter={filterState.type} />
    </section>
  );
}
