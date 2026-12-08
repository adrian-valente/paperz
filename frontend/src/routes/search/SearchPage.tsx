/**
 * Search page (`/search?q=…&mode=…&scope=…&…`; design §7; A8, slide 07). All state lives in the
 * URL (validated by `search-params.ts`), so a search is linkable and back/forward works:
 *
 * - the query sits large at the top of the page; typing debounces (~300 ms) and **replaces** the
 *   URL (and resets `page`); × clears it;
 * - one line under it says what is active ("23 results · Hybrid · library · any year", the
 *   citing paper as a pill); **Refine** unfolds the mode, scope and filters, whose changes
 *   **push** a new history entry;
 * - an empty query does not search: the syntax and the recent searches are shown instead.
 *
 * Results read like a reading list (`components/search/result-card.tsx`) with up to three
 * passages as quotations linking into the reader. States: skeletons in the results' layout, no
 * results (with ways to widen the search), a quiet `degraded` line (the meaning part was
 * unavailable → text matches only), a 503 for `mode=semantic` with a switch to hybrid, and an
 * error with retry. A new page or filter keeps the current results, dimmed, until the answer
 * arrives.
 */

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import { Collapsible } from "radix-ui";
import { Search, SlidersHorizontal, X } from "lucide-react";

import { rememberOnPaperLinkClick, useCurrentHref } from "@/components/papers/paper-list-context";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { StatusDot } from "@/components/primitives/status-dot";
import { shortPaperTypeLabel } from "@/components/primitives/paper-type-tokens";
import { SearchResultCard } from "@/components/search/result-card";
import { CitesFilter, SearchFilters } from "@/components/search/search-filters";
import { readRecentQueries, rememberQuery } from "@/components/search/search-recent";
import { useSearchResults } from "@/components/search/use-search";
import { ApiRequestError, unwrap, type PaperDetail } from "@/components/papers/use-papers";
import { useLabelPools, usePoolLabels } from "@/components/papers/use-paper-labels";
import { Button } from "@/components/ui/button";
import { citationTypeLabel } from "@/graph/citation-type-colors";
import { api } from "@/lib/api";
import { useSession } from "@/lib/auth";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";
import {
  SEARCH_PAGE_SIZE,
  searchToApiParams,
  searchToUrlParams,
  type SearchPageSearch,
} from "@/routes/search/search-params";
import { hasRefinements, refineSummary, resultCountText } from "@/routes/search/search-summary";

/** Debounce of the query box, in ms. */
const QUERY_DEBOUNCE_MS = 300;

const SYNTAX: readonly { code: string; meaning: string }[] = [
  { code: '"exact phrase"', meaning: "the words in this order" },
  { code: "-term", meaning: "leaves out papers with the term" },
  { code: "term1 or term2", meaning: "either word" },
  { code: "prefix*", meaning: "any completion" },
];

function SyntaxList() {
  return (
    <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-2 text-sm">
      {SYNTAX.map((row) => (
        <div key={row.code} className="contents">
          <dt>
            <code className="rounded-xs bg-surface-2 px-1.5 py-0.5 font-mono text-[0.8125rem] text-ink">{row.code}</code>
          </dt>
          <dd className="text-ink-2">{row.meaning}</dd>
        </div>
      ))}
    </dl>
  );
}

/** A calm card for the empty, no-result and error states. */
function StateCard({
  title,
  testId,
  tone,
  children,
}: {
  title: ReactNode;
  testId: string;
  tone?: "danger";
  children?: ReactNode;
}) {
  return (
    <div
      data-testid={testId}
      role={tone === "danger" ? "alert" : undefined}
      className="mt-6 flex flex-col items-start gap-3 rounded-lg bg-surface px-5 py-4 shadow-xs"
    >
      <p className="flex items-center gap-2 text-base font-semibold text-ink">
        {tone === "danger" && <StatusDot tone="danger" />}
        {title}
      </p>
      {children}
    </div>
  );
}

function ResultsSkeleton() {
  return (
    <div role="status" aria-label="Loading results" data-testid="search-loading" className="mt-2">
      {[0, 1, 2].map((row) => (
        <div key={row} className="border-b border-line py-[18px]">
          <SkeletonBlock className="h-5" style={{ width: `${[72, 58, 66][row]}%` }} />
          <SkeletonBlock className="mt-2.5 h-3.5 w-2/5" />
          <div className="mt-3.5 flex flex-col gap-2 border-l-2 border-line pl-3.5">
            <SkeletonBlock className="h-3.5 w-full" />
            <SkeletonBlock className="h-3.5 w-4/5" />
          </div>
        </div>
      ))}
    </div>
  );
}

export function SearchPage() {
  const search = useSearch({ from: "/search" });
  const navigate = useNavigate();
  const session = useSession();
  const href = useCurrentHref();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const topRef = useRef<HTMLElement | null>(null);

  const [inputValue, setInputValue] = useState(search.q ?? "");
  /** The q this page last wrote to the URL, so external changes (sidebar box, history) sync the
   * input but own navigations don't clobber typing. */
  const lastWrittenQ = useRef(search.q ?? "");
  const [refineOpen, setRefineOpen] = useState(false);

  // External q change (sidebar Enter on /search, back/forward): sync the input.
  useEffect(() => {
    const q = search.q ?? "";
    if (q !== lastWrittenQ.current) {
      lastWrittenQ.current = q;
      setInputValue(q);
    }
  }, [search.q]);

  // Arriving without a query: the field is where the work starts.
  useEffect(() => {
    if ((search.q ?? "") === "") inputRef.current?.focus();
    // Only on arrival.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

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
    topRef.current?.scrollIntoView({ block: "start" });
  };

  const clearQuery = () => {
    setInputValue("");
    lastWrittenQ.current = "";
    void navigate({ to: "/search", search: searchToUrlParams({ ...search, q: undefined, page: undefined }), replace: true });
    inputRef.current?.focus();
  };

  const apiParams = useMemo(() => searchToApiParams(search), [search]);
  const query = useSearchResults(apiParams);

  // The cited paper's title for the "Citing: <title>" pill.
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

  // Names for the summary line (the URL carries ids).
  const pools = useLabelPools();
  const poolLabels = usePoolLabels(search.pool ?? null);
  const summary = refineSummary(search, {
    type: search.type != null ? shortPaperTypeLabel(search.type) : null,
    label: poolLabels.data?.items.find((label) => label.id === search.label)?.name ?? null,
    pool: pools.data?.items.find((pool) => pool.id === search.pool)?.name ?? null,
    citationType: search.citationType != null ? citationTypeLabel(search.citationType) : null,
  });

  const q = search.q ?? "";
  const page = search.page ?? 1;
  const data = q.trim() === "" ? undefined : query.data;
  const total = data?.total ?? 0;
  const pageCount = Math.max(1, Math.ceil(total / SEARCH_PAGE_SIZE));
  const isSemantic503 =
    query.error instanceof ApiRequestError &&
    query.error.status === 503 &&
    (search.mode ?? "hybrid") === "semantic";

  // Remember queries that found something; the empty page lists them.
  useEffect(() => {
    if (data != null && !query.isPlaceholderData && data.total > 0 && q.trim() !== "") rememberQuery(q);
  }, [data, q, query.isPlaceholderData]);
  const recent = useMemo(() => (q.trim() === "" ? readRecentQueries() : []), [q]);

  return (
    <section ref={topRef} className="mx-auto w-full max-w-(--width-column) scroll-mt-6 pt-2 pb-16">
      <h1 className="sr-only">
        Search
      </h1>

      <div
        className={cn(
          "flex h-[60px] items-center gap-3.5 rounded-lg bg-surface pr-3 pl-5 shadow-sm",
          "focus-within:ring-[3px] focus-within:ring-focus",
        )}
      >
        <Search aria-hidden className="size-5 shrink-0 text-ink-2" />
        <label htmlFor="search-query" className="sr-only">
          Query
        </label>
        <input
          ref={inputRef}
          id="search-query"
          type="search"
          value={inputValue}
          onChange={(event) => setInputValue(event.target.value)}
          placeholder="Search papers, passages, notes"
          autoComplete="off"
          spellCheck={false}
          className={cn(
            "h-full min-w-0 flex-1 bg-transparent font-serif text-[1.625rem] leading-8 text-ink outline-none",
            "placeholder:text-ink-2/70 [&::-webkit-search-cancel-button]:hidden",
          )}
        />
        {inputValue !== "" && (
          <button
            type="button"
            onClick={clearQuery}
            aria-label="Clear the query"
            className="grid size-8 shrink-0 place-items-center rounded-full text-ink-2 outline-none transition-colors duration-(--duration-fast) hover:bg-surface-2 hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60 [&_svg]:size-4"
          >
            <X aria-hidden />
          </button>
        )}
      </div>

      <Collapsible.Root open={refineOpen} onOpenChange={setRefineOpen}>
        <div className="mt-3.5 flex min-h-8 flex-wrap items-center gap-x-2.5 gap-y-2 text-sm text-ink-2">
          {data != null && (
            <>
              <span data-testid="search-count" className="font-[560] text-ink">
                {resultCountText(total)}
              </span>
              <span aria-hidden className="text-ink-3">
                ·
              </span>
            </>
          )}
          <span data-testid="refine-summary">{summary.join(" · ")}</span>
          <CitesFilter value={search} citesTitle={citesQuery.data?.title} onChange={changeFilters} />
          <Collapsible.Trigger asChild>
            <button
              type="button"
              className={cn(
                "ml-auto inline-flex h-8 items-center gap-1.5 rounded-md bg-surface px-3 text-sm font-[560] text-ink shadow-xs outline-none",
                "transition-colors duration-(--duration-fast) hover:bg-surface-2 focus-visible:ring-2 focus-visible:ring-ring/60",
                "data-[state=open]:bg-surface-2 [&_svg]:size-3.5 [&_svg]:text-ink-2",
              )}
            >
              <SlidersHorizontal aria-hidden />
              Refine
            </button>
          </Collapsible.Trigger>
        </div>
        <Collapsible.Content className="mt-2.5 data-[state=open]:animate-in data-[state=open]:fade-in-0 data-[state=open]:slide-in-from-top-1 data-[state=open]:duration-(--duration-base)">
          <SearchFilters value={search} onChange={changeFilters} />
        </Collapsible.Content>
      </Collapsible.Root>

      {q.trim() === "" ? (
        <div data-testid="search-help" className="mt-8 grid gap-8 sm:grid-cols-[minmax(0,1fr)_minmax(0,14rem)]">
          <section aria-labelledby="search-syntax" className="flex flex-col gap-3">
            <h2 id="search-syntax" className="caps">
              Search syntax
            </h2>
            <p className="text-sm text-ink-2">
              Full text and meaning, over titles, abstracts, summaries, PDF passages and annotations.
            </p>
            <SyntaxList />
          </section>
          {recent.length > 0 && (
            <section aria-labelledby="search-recent" className="flex flex-col gap-3">
              <h2 id="search-recent" className="caps">
                Recent
              </h2>
              <ul className="flex flex-col gap-1.5 text-sm">
                {recent.map((item) => (
                  <li key={item}>
                    <Link
                      to="/search"
                      search={searchToUrlParams({ ...search, q: item, page: undefined })}
                      className="font-serif text-[0.9375rem] text-accent-text underline-offset-2 hover:underline"
                    >
                      {item}
                    </Link>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      ) : query.isPending ? (
        <ResultsSkeleton />
      ) : query.isError ? (
        isSemantic503 ? (
          <StateCard testId="search-503" tone="danger" title="Meaning search is unavailable">
            <p className="text-sm text-ink-2">{query.error.message}</p>
            <Button size="sm" variant="outline" onClick={() => changeFilters({ ...search, mode: "hybrid", page: undefined })}>
              Switch to hybrid search
            </Button>
          </StateCard>
        ) : (
          <StateCard testId="search-error" tone="danger" title="Search failed">
            <p className="text-sm text-ink-2">{query.error.message}</p>
            <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
              Retry
            </Button>
          </StateCard>
        )
      ) : data == null ? null : (
        <>
          {data.degraded != null && data.degraded !== "" && (
            <p data-testid="search-degraded" className="mt-3 flex items-center gap-2 text-sm text-ink-2">
              <StatusDot tone="amber" />
              <span>
                <span className="text-ink">Meaning unavailable</span>, showing text matches only — {data.degraded}
              </span>
            </p>
          )}
          {total === 0 ? (
            <StateCard testId="search-empty" title={<>No paper matches “{q}”</>}>
              <p className="text-sm text-ink-2">
                {hasRefinements(search) ? "With the current refinements. " : ""}Try other words, or widen the search:
              </p>
              <div className="flex flex-wrap gap-2">
                {(search.mode ?? "hybrid") !== "hybrid" && (
                  <Button size="sm" variant="outline" onClick={() => changeFilters({ ...search, mode: undefined })}>
                    Search text and meaning
                  </Button>
                )}
                {search.scope !== "all" && (
                  <Button size="sm" variant="outline" onClick={() => changeFilters({ ...search, scope: "all" })}>
                    Include references
                  </Button>
                )}
                {hasRefinements(search) && (
                  <Button size="sm" variant="ghost" onClick={() => changeFilters({ q: search.q })}>
                    Reset filters
                  </Button>
                )}
              </div>
              <SyntaxList />
            </StateCard>
          ) : (
            <>
              <ul
                data-testid="search-results"
                aria-label="Results"
                aria-busy={query.isPlaceholderData}
                // Opening a result records the page's results for J / K and the back link.
                onClickCapture={rememberOnPaperLinkClick(() => ({
                  ids: data.results.map((result) => result.paper.id),
                  label: "Search",
                  href,
                }))}
                className={cn(
                  "mt-2 transition-opacity duration-(--duration-fast)",
                  query.isPlaceholderData && "opacity-60",
                )}
              >
                {data.results.map((result) => (
                  <SearchResultCard
                    key={result.paper.id}
                    result={result}
                    query={q}
                    scope={search.scope}
                    currentUserId={session.data?.id ?? null}
                  />
                ))}
              </ul>
              {pageCount > 1 && (
                <nav
                  aria-label="Result pages"
                  data-testid="search-pagination"
                  className="mt-6 flex items-center justify-between gap-4 text-sm text-ink-2"
                >
                  <span>
                    Page {page} of {pageCount}
                  </span>
                  <span className="flex gap-2">
                    <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => goToPage(page - 1)}>
                      Previous
                    </Button>
                    <Button variant="outline" size="sm" disabled={page >= pageCount} onClick={() => goToPage(page + 1)}>
                      Next
                    </Button>
                  </span>
                </nav>
              )}
            </>
          )}
        </>
      )}
    </section>
  );
}
