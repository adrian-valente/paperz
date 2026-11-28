/**
 * Library page (`/library`, objective 8): the add-paper dialog, the filters (status, needs-PDF,
 * seed vs. explored, year range, ILIKE title search) and the cursor-paginated table. The title
 * search is debounced so each keystroke does not fire a request.
 */

import { useEffect, useMemo, useState } from "react";

import { AddPaperDialog } from "@/components/papers/add-paper-dialog";
import { LibraryFilters } from "@/routes/library/library-filters";
import {
  INITIAL_FILTERS,
  toLibraryFilters,
  type LibraryFilterState,
} from "@/routes/library/library-filter-state";
import { LibraryTable } from "@/routes/library/library-table";

/** Debounce for the title search box, in ms. */
const SEARCH_DEBOUNCE_MS = 300;

export function LibraryPage() {
  const [filterState, setFilterState] = useState<LibraryFilterState>(INITIAL_FILTERS);
  const [debouncedQ, setDebouncedQ] = useState("");

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQ(filterState.q), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [filterState.q]);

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
            Every paper in your library, seeds and explored references alike.
          </p>
        </div>
        <AddPaperDialog />
      </header>
      <LibraryFilters value={filterState} onChange={setFilterState} />
      <LibraryTable filters={filters} typeFilter={filterState.type} />
    </section>
  );
}
