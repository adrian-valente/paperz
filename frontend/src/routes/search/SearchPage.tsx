/**
 * Search page (`/search?q=…&mode=…&scope=…&…`, objective 4, design §7). All state lives in the
 * URL (validated by `search-params.ts`), so a search is linkable and back/forward works:
 *
 * - typing in the query box debounces (~300 ms) and **replaces** the URL (and resets `page`);
 * - filter and pagination changes **push** a new history entry;
 * - an empty query does not search: a short syntax help is shown instead
 *   (quotes for phrases, `-term` to exclude, `or` to widen).
 *
 * `GET /api/v1/search` is the T40 contract (implemented by T44 in parallel); results render as
 * one card per paper (`components/search/result-card.tsx`) with the matching passages linking
 * into the reader. States: loading skeletons, empty results, a non-blocking `degraded` notice
 * (semantic part unavailable → text matches only), a 503 for `mode=semantic` with a button to
 * switch to hybrid, and a generic error with retry.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearch } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";

import { SearchResultCard } from "@/components/search/result-card";
import { SearchFilters, SearchFiltersReset } from "@/components/search/search-filters";
import { useSearchResults } from "@/components/search/use-search";
import { ApiRequestError, unwrap, type PaperDetail } from "@/components/papers/use-papers";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import {
  SEARCH_PAGE_SIZE,
  searchToApiParams,
  searchToUrlParams,
  type SearchPageSearch,
} from "@/routes/search/search-params";

/** Debounce of the query box, in ms. */
const QUERY_DEBOUNCE_MS = 300;

const SYNTAX_HELP =
  'Syntax: "exact phrase" · -term to exclude · term1 or term2 · prefix* matches completions.';

export function SearchPage() {
  const search = useSearch({ from: "/search" });
  const navigate = useNavigate();

  const [inputValue, setInputValue] = useState(search.q ?? "");
  /** The q this page last wrote to the URL, so external changes (header box, history) sync the
   * input but own navigations don't clobber typing. */
  const lastWrittenQ = useRef(search.q ?? "");

  // External q change (header Enter on /search, back/forward): sync the input.
  useEffect(() => {
    const q = search.q ?? "";
    if (q !== lastWrittenQ.current) {
      lastWrittenQ.current = q;
      setInputValue(q);
    }
  }, [search.q]);

  // Debounce the query box into the URL (replace; a new query restarts at page 1). The effect
  // re-runs when the URL lands, but then inputValue already equals search.q, so it returns.
  useEffect(() => {
    if (inputValue === (search.q ?? "")) return;
    const timer = setTimeout(() => {
      const q = inputValue.trim();
      lastWrittenQ.current = q;
      void navigate({
        to: "/search",
        search: searchToUrlParams({ ...search, q: q === "" ? undefined : q, page: undefined }),
        replace: true,
      });
    }, QUERY_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [inputValue, search, navigate]);

  /** Filter change: push a history entry, keep the query, restart at page 1. */
  const changeFilters = (next: SearchPageSearch) => {
    void navigate({ to: "/search", search: searchToUrlParams({ ...next, page: undefined }) });
  };

  const goToPage = (page: number) => {
    void navigate({ to: "/search", search: searchToUrlParams({ ...search, page }) });
  };

  const apiParams = useMemo(() => searchToApiParams(search), [search]);
  const query = useSearchResults(apiParams);

  // The cited paper's title for the "Citing: <title>" chip.
  const citesQuery = useQuery({
    queryKey: queryKeys.papers.detail(search.cites ?? "none"),
    queryFn: () =>
      unwrap<PaperDetail>(
        api.GET("/api/v1/papers/{paper_id}", {
          params: { path: { paper_id: search.cites ?? "" } },
        }),
      ),
    enabled: search.cites != null,
  });

  const q = search.q ?? "";
  const page = search.page ?? 1;
  const data = query.data;
  const total = data?.total ?? 0;
  const pageCount = Math.max(1, Math.ceil(total / SEARCH_PAGE_SIZE));
  const isSemantic503 =
    query.error instanceof ApiRequestError &&
    query.error.status === 503 &&
    (search.mode ?? "hybrid") === "semantic";

  return (
    <section className="flex flex-col gap-4">
      <header>
        <h1 className="text-2xl font-semibold tracking-tight">Search</h1>
        <p className="text-sm text-muted-foreground">
          Full text and meaning over titles, abstracts, summaries, PDF passages and annotations.
        </p>
      </header>

      <div className="flex flex-col gap-1.5">
        <Label htmlFor="search-query">Query</Label>
        <Input
          id="search-query"
          value={inputValue}
          onChange={(event) => setInputValue(event.target.value)}
          placeholder='e.g. "attention mechanism", diffusion -survey, retrieval or embedding'
          className="max-w-2xl"
          autoComplete="off"
        />
      </div>

      <SearchFilters value={search} citesTitle={citesQuery.data?.title} onChange={changeFilters} />
      <SearchFiltersReset value={search} onChange={changeFilters} />

      {q.trim() === "" ? (
        <Alert data-testid="search-help">
          <AlertTitle>Type a query to search the library</AlertTitle>
          <AlertDescription>{SYNTAX_HELP}</AlertDescription>
        </Alert>
      ) : query.isPending ? (
        <div className="flex flex-col gap-3" data-testid="search-loading">
          <Skeleton className="h-28 w-full" />
          <Skeleton className="h-28 w-full" />
          <Skeleton className="h-28 w-full" />
        </div>
      ) : query.isError ? (
        isSemantic503 ? (
          <Alert variant="destructive" data-testid="search-503">
            <AlertTitle>Semantic search is unavailable</AlertTitle>
            <AlertDescription className="flex flex-col items-start gap-2">
              <span>{query.error.message}</span>
              <Button
                size="sm"
                variant="outline"
                onClick={() => changeFilters({ ...search, mode: "hybrid", page: undefined })}
              >
                Switch to hybrid search
              </Button>
            </AlertDescription>
          </Alert>
        ) : (
          <Alert variant="destructive" data-testid="search-error">
            <AlertTitle>Search failed</AlertTitle>
            <AlertDescription className="flex flex-col items-start gap-2">
              <span>{query.error.message}</span>
              <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
                Retry
              </Button>
            </AlertDescription>
          </Alert>
        )
      ) : data == null ? null : (
        <>
          {data.degraded != null && data.degraded !== "" && (
            <Alert data-testid="search-degraded">
              <AlertTitle>Semantic search unavailable</AlertTitle>
              <AlertDescription>
                Showing text matches only — {data.degraded}
              </AlertDescription>
            </Alert>
          )}
          {total === 0 ? (
            <Alert data-testid="search-empty">
              <AlertTitle>No results</AlertTitle>
              <AlertDescription>
                No paper matches “{q}” with the current filters. {SYNTAX_HELP}
              </AlertDescription>
            </Alert>
          ) : (
            <>
              <p className="text-sm text-muted-foreground" data-testid="search-count">
                {total} {total === 1 ? "result" : "results"} · page {page} of {pageCount}
              </p>
              <div className="flex flex-col gap-3" data-testid="search-results">
                {data.results.map((result) => (
                  <SearchResultCard key={result.paper.id} result={result} />
                ))}
              </div>
              <div className="flex items-center gap-2" data-testid="search-pagination">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={page <= 1}
                  onClick={() => goToPage(page - 1)}
                >
                  Previous
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={page >= pageCount}
                  onClick={() => goToPage(page + 1)}
                >
                  Next
                </Button>
              </div>
            </>
          )}
        </>
      )}
    </section>
  );
}
