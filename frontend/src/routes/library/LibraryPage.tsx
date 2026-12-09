/**
 * Library page (`/library`, sprint 5 / U2, slides 02 and 03): the view's serif title with its
 * count and "Add paper", the filter bar (free-form filter, Type / Label / Origin / Year pills,
 * sort), and the A5 reading list grouped by day added, virtualized over every loaded page.
 *
 * The URL is the state (`/library?seed=all&label_id=…&type=…&year_from=…&year_to=…&q=…&sort=…`),
 * so a filtered or sorted view is linkable and the sidebar's entries (Library, a label) are plain
 * links to it.
 * The free-form field is debounced: its text is written to the URL (replacing the history
 * entry) after a pause; pills and sort push an entry. The library route has no
 * `validateSearch` in the frozen route table, so the search is read loosely.
 *
 * R4: the list shows the resolved papers only (the API's default scope); the removed controls
 * (status, needs-PDF, unexplored, pool) are gone and their old URL params are ignored.
 *
 * Follow-up S1: the sort menu orders the list by the day added, the year, the title or the first
 * author (server-side), and the reading list's headings follow the order of the rows it shows.
 *
 * Follow-up F1: the seeds are the default view everywhere (no `seed` param); the Origin pill
 * widens to Explored or All papers (`seed=explored`, `seed=all`), and the legacy `seed=seed` is
 * rewritten to no param. A seeds view that comes up empty under a label or another filter
 * offers to show all the papers that match instead.
 */

import { useNavigate, useSearch } from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { AddPaperDialog } from "@/components/papers/add-paper-dialog";
import { usePaperList } from "@/components/papers/use-papers";
import { SkeletonBlock, SkeletonList } from "@/components/primitives/skeletons";
import { Button } from "@/components/ui/button";
import { useLibraryCounts } from "@/lib/use-library-counts";
import {
  clearFilters,
  DEFAULT_SEED,
  filtersToSearch,
  hasActiveFilters,
  isLegacySeedSearch,
  LABEL_FILTER_ALL,
  libraryView,
  matchesTypeFilter,
  presetCountValue,
  searchToFilters,
  sortGrouping,
  toLibraryFilters,
  type LibraryFilterState,
  type SeedFilter,
} from "@/routes/library/library-filter-state";
import { LibraryFilterBar } from "@/routes/library/library-filters";
import { PaperRow, PaperRowException, PaperTypeCell } from "@/routes/library/paper-row";
import { ReadingList } from "@/routes/library/reading-list";
import { papersCountLabel } from "@/routes/library/reading-list-entries";
import { useAllPoolLabels } from "@/routes/library/use-all-pool-labels";
import { LiveSubstepFeed } from "@/routes/library/use-live-substeps";

/** Debounce for the free-form filter, in ms. */
const SEARCH_DEBOUNCE_MS = 300;

const VIEW_TITLES = { all: "All papers", seeds: "Seeds", explored: "Explored" } as const;
const VIEW_NOTES = { seeds: "added by you", explored: "found in references" } as const;

/** A label view's count names its origin (F1): "3 seeds", "9 explored papers", "12 papers". */
function labelCountLabel(count: number, origin: SeedFilter): string {
  if (origin === "seed") return `${count} ${count === 1 ? "seed" : "seeds"}`;
  if (origin === "explored") return `${count} explored ${count === 1 ? "paper" : "papers"}`;
  return papersCountLabel(count);
}

export function LibraryPage() {
  const search = useSearch({ strict: false }) as Record<string, unknown>;
  const navigate = useNavigate();
  const state = useMemo(() => searchToFilters(search), [search]);

  // F1: the pre-F1 `seed=seed` is the default now; drop it from the URL (same view).
  const legacySeed = isLegacySeedSearch(search);
  useEffect(() => {
    if (legacySeed) void navigate({ to: "/library", search: filtersToSearch(state), replace: true });
  }, [legacySeed, state, navigate]);

  // The free-form field: typed text stays local until the pause, then goes to the URL. A change
  // of `q` that this page did not write (Clear filters, a link, Back) replaces the typed text.
  const [draft, setDraft] = useState(state.q);
  const [writtenQ, setWrittenQ] = useState(state.q);
  const [seenQ, setSeenQ] = useState(state.q);
  if (state.q !== seenQ) {
    setSeenQ(state.q);
    if (state.q !== writtenQ) setDraft(state.q);
  }

  useEffect(() => {
    const next = draft.trim();
    if (next === state.q.trim()) return;
    const timer = setTimeout(() => {
      setWrittenQ(next);
      void navigate({ to: "/library", search: filtersToSearch({ ...state, q: next }), replace: true });
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [draft, state, navigate]);

  const setFilters = (next: LibraryFilterState) => {
    const q = draft.trim();
    setWrittenQ(q);
    void navigate({ to: "/library", search: filtersToSearch({ ...next, q }) });
  };
  const resetFilters = () => {
    setDraft("");
    setWrittenQ("");
    void navigate({ to: "/library", search: filtersToSearch(clearFilters(state)) });
  };
  const showAllOrigins = () => setFilters({ ...state, seed: "all" });

  const filters = useMemo(() => toLibraryFilters(state), [state]);
  const query = usePaperList(filters, { keepPreviousData: true });
  const counts = useLibraryCounts();
  const labelFiltered = state.labelId !== LABEL_FILTER_ALL;
  const labelsQuery = useAllPoolLabels({ enabled: labelFiltered });

  const items = useMemo(
    () =>
      (query.data?.pages ?? [])
        .flatMap((page) => page.items)
        .filter((paper) => matchesTypeFilter(paper, state.type)),
    [query.data, state.type],
  );
  const placeholder = query.isPlaceholderData;
  const hasNextPage = query.hasNextPage && !placeholder;
  // The order of the rows on screen: the URL's once its rows have arrived (until then the
  // previous view's rows stand in, dimmed, under their own headings).
  const [shownSort, setShownSort] = useState(state.sort);
  if (shownSort !== state.sort && query.data !== undefined && !placeholder) setShownSort(state.sort);
  const viewKey = useMemo(() => JSON.stringify(filters), [filters]);

  const labelName = labelFiltered
    ? (labelsQuery.data?.find((entry) => entry.label.id === state.labelId)?.label.name ??
      items
        .flatMap((item) => item.labels ?? [])
        .find((chip) => chip.label_id === state.labelId)?.name ??
      null)
    : null;

  // The view's title and count: a preset count when the view is a preset (All, Seeds, Explored,
  // one label), else the filtered total once every page is loaded, else no count.
  const view = libraryView(state);
  const title =
    view.kind === "label"
      ? (labelName ?? (labelsQuery.isPending ? null : "Label"))
      : VIEW_TITLES[view.kind];
  let count: number | null | undefined;
  if (view.presetCount !== null) {
    count =
      counts.data !== undefined ? presetCountValue(counts.data, view.presetCount) : counts.isError ? null : undefined;
  } else if (query.isPending || placeholder) {
    count = undefined;
  } else {
    count = query.data !== undefined && !query.hasNextPage ? items.length : null;
  }
  const note = view.kind === "seeds" || view.kind === "explored" ? VIEW_NOTES[view.kind] : null;

  // One "Add paper" button on the page (the header's); the empty state's call to action opens it.
  const addPaperRef = useRef<HTMLDivElement>(null);
  const openAddPaper = () => addPaperRef.current?.querySelector("button")?.click();

  const filtered = hasActiveFilters(state);
  // F1: a seeds view narrowed by a label or another filter (its empty state offers all papers).
  const seedsNarrowed = filtered && state.seed === DEFAULT_SEED;
  const labelOnly = labelFiltered && view.presetCount !== null;
  // All the label's library papers (`labels` omits a label no library paper carries: 0).
  const labelTotal = labelFiltered && counts.data !== undefined ? (counts.data.labels?.[state.labelId] ?? 0) : undefined;
  // An empty library has nothing to filter: the filter row stays out until the first paper.
  const emptyLibrary =
    !filtered && !query.isPending && !query.isError && items.length === 0 && !hasNextPage && !placeholder;
  let content;
  if (query.isPending) {
    content = (
      <>
        <div aria-hidden className="flex h-(--height-list-row) items-end border-b border-line px-1 pb-2.5">
          <SkeletonBlock className="h-3 w-28" />
        </div>
        <SkeletonList rows={8} label="Loading papers" />
      </>
    );
  } else if (query.isError && query.data === undefined) {
    content = (
      <ListMessage title="The library could not be loaded.">
        <p>{query.error.message}</p>
        <Button variant="outline" size="sm" onClick={() => void query.refetch()}>
          Try again
        </Button>
      </ListMessage>
    );
  } else if (items.length === 0 && !hasNextPage && !placeholder) {
    content = seedsNarrowed && labelOnly ? (
      <ListMessage title="No seed carries this label.">
        <p>
          {labelTotal === undefined
            ? "Papers found in references may carry it."
            : labelTotal === 0
              ? "No paper in the library carries it yet."
              : `${papersCountLabel(labelTotal)} found in references ${labelTotal === 1 ? "carries" : "carry"} it.`}
        </p>
        {labelTotal !== 0 && (
          <Button variant="outline" size="sm" onClick={showAllOrigins}>
            Show all papers with this label
          </Button>
        )}
      </ListMessage>
    ) : seedsNarrowed ? (
      <ListMessage title="No seeds match these filters.">
        <p>Papers found in references may match: widen the origin, or try fewer filters.</p>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" onClick={showAllOrigins}>
            Show all papers that match
          </Button>
          <Button variant="ghost" size="sm" onClick={resetFilters}>
            Clear filters
          </Button>
        </div>
      </ListMessage>
    ) : filtered ? (
      <ListMessage title="No papers match these filters.">
        <p>Try fewer filters, or another word in the filter field.</p>
        <Button variant="outline" size="sm" onClick={resetFilters}>
          Clear filters
        </Button>
      </ListMessage>
    ) : (
      <ListMessage title="No papers yet.">
        <p>
          Add a paper by its DOI, arXiv ID, or a bioRxiv or PubMed link. Its references are explored
          for you, and each paper appears here once it is resolved.
        </p>
        <Button variant="outline" size="sm" onClick={openAddPaper}>
          Add your first paper
        </Button>
      </ListMessage>
    );
  } else {
    content = (
      <ReadingList
        items={items}
        label="Papers"
        backLabel={title ?? "Library"}
        grouping={sortGrouping(shownSort)}
        viewKey={viewKey}
        hasNextPage={hasNextPage}
        isFetchingNextPage={query.isFetchingNextPage}
        nextPageError={query.isFetchNextPageError}
        fetchNextPage={() => void query.fetchNextPage({ cancelRefetch: false })}
        dimmed={placeholder}
        renderRow={(item, { tabbable }) => (
          <PaperRow
            item={item}
            tabbable={tabbable}
            hoverActions
            showSeedMark={state.seed !== DEFAULT_SEED}
            priorityLabelId={labelFiltered ? state.labelId : undefined}
            trailing={
              <>
                <PaperRowException item={item} />
                <PaperTypeCell item={item} />
              </>
            }
          />
        )}
      />
    );
  }

  return (
    <section className="mx-auto flex w-full max-w-[848px] flex-col pb-10">
      <LiveSubstepFeed />
      <header className="flex items-end gap-3 pt-5 pb-[18px]">
        {/* The page is the Library (the place); the serif title names the view within it. */}
        <h1 className="sr-only">Library</h1>
        <h2 className="min-w-0 truncate font-serif text-page font-semibold tracking-[-0.01em] text-ink">
          {title ?? <InlineSkeleton className="h-6 w-48" />}
        </h2>
        <span className="shrink-0 pb-1 text-sm whitespace-nowrap text-ink-2">
          {count === undefined ? (
            <InlineSkeleton className="h-3 w-16" />
          ) : count === null ? null : view.kind === "label" ? (
            labelCountLabel(count, state.seed)
          ) : (
            <>
              {papersCountLabel(count)}
              {note !== null && ` · ${note}`}
            </>
          )}
        </span>
        <span className="flex-1" />
        <div ref={addPaperRef} className="shrink-0">
          <AddPaperDialog />
        </div>
      </header>
      {!emptyLibrary && (
        <LibraryFilterBar
          value={state}
          onChange={setFilters}
          query={draft}
          onQueryChange={setDraft}
          labelName={labelName}
        />
      )}
      <div className="-mt-2">{content}</div>
    </section>
  );
}

/** A skeleton bar that sits inside text (a title or a count still loading). */
function InlineSkeleton({ className }: { className: string }) {
  return <span aria-hidden className={`inline-block rounded-[6px] bg-surface-sunk align-middle ${className}`} />;
}

/** An empty or error state in the deck's voice: a sentence, a hint, one action. */
function ListMessage({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex max-w-[60ch] flex-col items-start gap-3 pt-14 pb-10 text-sm text-ink-2">
      <h3 className="font-serif text-lead text-ink">{title}</h3>
      {children}
    </div>
  );
}
