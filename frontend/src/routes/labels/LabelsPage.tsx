/**
 * Labels overview (`/labels`; sprint 5, slide 09's "All labels"; design §9.1/§9.5; R3 manual
 * pools):
 *
 *   Labels  111 in 3 pools                                  [+ New label]
 *   ( Filter names, aliases, descriptions )        Show archived      (filter above 20 labels)
 *   RECENTLY CREATED  ● Minimal Agent Harnesses · Methods · by LLM from Freehand
 *   ⌄ MY LABELS 1 [manual]                                            manual pools first
 *     ● AI Benchmark                       3   Review · 3 days ago   you
 *   ⌄ TOPICS 54
 *     ● Agent Harness  agent scaffold      6   No review             LLM
 *
 * Each pool is a disclosure group (open by default, remembered per browser); each label one row
 * opening its page (`LabelRow`). "New label" is the one primary action. Archived pools and merged
 * labels stay out of the way behind "Show archived". The filter matches names, aliases and
 * descriptions across every pool and the recent feed. Empty state without pools (admins get a
 * link to Label pools). SSE `label.created` invalidates `["labels"]`, so new labels appear live;
 * review states follow `review.updated` and builds started here (`review-build-store`).
 */

import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ChevronRight, Plus, Search, X } from "lucide-react";
import { useId, useMemo, useRef, useState } from "react";

import { CreateLabelDialog } from "@/components/labels/label-dialogs";
import { LabelRow } from "@/components/labels/label-row";
import { TAG } from "@/components/labels/label-ui";
import {
  useLabelPools,
  usePoolsLabels,
  useRecentLabels,
  type LabelOut,
  type LabelPoolOut,
} from "@/components/labels/use-labels";
import { LINK, QUIET_BUTTON } from "@/components/papers/paper-ui";
import { ApiRequestError, type PaperDetail } from "@/components/papers/use-papers";
import { readRememberedOpen, rememberOpen } from "@/components/primitives/disclosure-memory";
import { flipScopeOf, followingElements } from "@/components/primitives/dom";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { useFlip } from "@/components/primitives/use-flip";
import { useReviewBuildLive } from "@/components/reviews/review-build-store";
import { formatAgo } from "@/components/reviews/review-time";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { useSession } from "@/lib/auth";
import { DURATION } from "@/lib/motion";
import { queryKeys } from "@/lib/query-keys";
import { cn } from "@/lib/utils";

/** The filter field appears above this many labels. */
export const FILTER_MIN_LABELS = 20;
/** Recently created labels shown before "Show more". */
const RECENT_SHOWN = 3;
const RECENT_MAX = 10;
/** Where the overview remembers its open pools (`disclosure-memory`). */
const MEMORY_SCOPE = "labels-overview";

/** Lowercased haystack of a label for the filter box: name, aliases, description. */
function labelHaystack(label: LabelOut): string {
  return [label.name, ...(label.aliases ?? []), label.description ?? ""].join("\n").toLowerCase();
}

/** Manual pools first (R3: "My labels" style, never labelled by the LLM), then by name. */
function poolOrder(a: LabelPoolOut, b: LabelPoolOut): number {
  return Number(a.auto_label) - Number(b.auto_label) || a.name.localeCompare(b.name);
}

export function LabelsPage() {
  useReviewBuildLive();
  const pools = useLabelPools(true);
  const recent = useRecentLabels();
  const { data: user } = useSession();
  const [query, setQuery] = useState("");
  const [showArchived, setShowArchived] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);

  const allPools = useMemo(() => [...(pools.data ?? [])].sort(poolOrder), [pools.data]);
  const activePools = useMemo(() => allPools.filter((pool) => pool.archived_at == null), [allPools]);
  const archivedPools = useMemo(() => allPools.filter((pool) => pool.archived_at != null), [allPools]);
  const shownPools = showArchived ? [...activePools, ...archivedPools] : activePools;
  const labelQueries = usePoolsLabels(
    shownPools.map((pool) => pool.id),
    { includeMerged: showArchived },
  );

  const totalLabels = activePools.reduce((sum, pool) => sum + pool.label_count, 0);
  const needle = query.trim().toLowerCase();
  const showFilter = totalLabels > FILTER_MIN_LABELS || needle !== "";

  const groups = shownPools.map((pool, index) => {
    const result = labelQueries[index];
    const all = result?.data ?? [];
    const names = new Map(all.map((label) => [label.id, label.name]));
    const kept = all.filter((label) => showArchived || label.merged_into == null);
    const sorted = [...kept].sort(
      (a, b) => Number(a.merged_into != null) - Number(b.merged_into != null) || a.name.localeCompare(b.name),
    );
    const visible = needle === "" ? sorted : sorted.filter((label) => labelHaystack(label).includes(needle));
    return { pool, labels: visible, names, pending: result?.isPending ?? true, error: result?.error ?? null };
  });
  const noMatch = needle !== "" && groups.every((group) => !group.pending && group.labels.length === 0);

  let content;
  if (pools.isPending) {
    content = <OverviewSkeleton />;
  } else if (pools.isError) {
    content = (
      <div role="alert" className="flex flex-wrap items-center gap-3 rounded-lg bg-danger-soft px-4 py-3 text-[0.8125rem] text-danger">
        <span>
          <span className="font-semibold">Could not load the label pools.</span>{" "}
          {pools.error instanceof Error ? pools.error.message : ""}
        </span>
        <Button variant="outline" size="sm" className="ml-auto h-7" onClick={() => void pools.refetch()}>
          Try again
        </Button>
      </div>
    );
  } else if (allPools.length === 0) {
    content = (
      <div className="flex max-w-[60ch] flex-col items-start gap-3 pt-10 pb-10 text-sm text-ink-2">
        <h2 className="font-serif text-lead text-ink">No label pools yet</h2>
        <p>
          A pool is a family of labels (topics, methods…) with its own guidance for the LLM. paperz starts
          with none: once a pool exists, labelling starts with the next analyzed paper.
        </p>
        {user?.role === "admin" ? (
          <Link to="/admin/labels" className={LINK}>
            Create your first pool in Label pools
          </Link>
        ) : (
          <p>Ask an admin to create the first pool.</p>
        )}
      </div>
    );
  } else {
    content = (
      <>
        <div className="flex items-center gap-3 pb-1">
            {showFilter && (
              <label className="flex h-[30px] min-w-0 flex-1 items-center gap-2 rounded-full bg-surface-2 px-2.5 text-[0.8125rem] text-ink-2 focus-within:ring-2 focus-within:ring-ring/60">
                <Search aria-hidden className="size-3.5 shrink-0" />
                <input
                  type="search"
                  aria-label="Filter labels"
                  placeholder="Filter names, aliases, descriptions"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Escape" && query !== "") {
                      event.preventDefault();
                      setQuery("");
                    }
                  }}
                  className="min-w-0 flex-1 bg-transparent text-ink outline-none placeholder:text-ink-2 [&::-webkit-search-cancel-button]:appearance-none"
                />
                {query !== "" && (
                  <button
                    type="button"
                    aria-label="Clear the filter"
                    onClick={() => setQuery("")}
                    className="-mr-1 flex size-5 shrink-0 items-center justify-center rounded-full text-ink-2 outline-none hover:bg-surface hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60"
                  >
                    <X aria-hidden className="size-3" />
                  </button>
                )}
              </label>
            )}
            <Button
              type="button"
              variant="ghost"
              aria-pressed={showArchived}
              className={cn(QUIET_BUTTON, "ml-auto shrink-0", showArchived && "bg-surface-2 text-ink")}
              onClick={() => setShowArchived((value) => !value)}
            >
              Show archived
            </Button>
        </div>
        <RecentFeed query={recent} needle={needle} pools={allPools} />
        {noMatch && (
          <p className="pt-8 text-[0.84375rem] text-ink-2">
            No label matches “{query.trim()}”.{" "}
            <button type="button" className={LINK} onClick={() => setQuery("")}>
              Clear the filter
            </button>
          </p>
        )}
        {groups.map((group) =>
          needle !== "" && !group.pending && group.labels.length === 0 ? null : (
            <PoolGroup
              key={group.pool.id}
              pool={group.pool}
              labels={group.labels}
              mergedNames={group.names}
              pending={group.pending}
              error={group.error}
              forceOpen={needle !== ""}
            />
          ),
        )}
        {showArchived && archivedPools.length === 0 && groups.every((group) => group.labels.every((l) => l.merged_into == null)) && (
          <p className="pt-6 text-[0.8125rem] text-ink-2">No archived pools or merged labels.</p>
        )}
      </>
    );
  }

  return (
    <section className="mx-auto flex w-full max-w-(--width-column) flex-col pt-2 pb-10">
      <header className="flex items-end gap-3 pb-[18px]">
        <h1 className="font-serif text-page font-semibold tracking-[-0.01em] text-ink">Labels</h1>
        <span className="pb-1 text-sm whitespace-nowrap text-ink-2" data-testid="labels-summary">
          {pools.data !== undefined && activePools.length > 0 &&
            `${totalLabels} in ${activePools.length} pool${activePools.length === 1 ? "" : "s"}`}
        </span>
        <span className="flex-1" />
        <Button type="button" onClick={() => setCreateOpen(true)} disabled={activePools.length === 0}>
          <Plus aria-hidden className="size-4" />
          New label
        </Button>
      </header>
      {content}
      <CreateLabelDialog open={createOpen} onOpenChange={setCreateOpen} pools={pools.data ?? []} />
    </section>
  );
}

function OverviewSkeleton() {
  return (
    <div role="status" aria-label="Loading labels" aria-busy className="flex flex-col motion-safe:animate-pulse">
      {[0, 1].map((group) => (
        <div key={group} className="mt-7 first:mt-2">
          <SkeletonBlock className="mb-3 h-3 w-24" />
          {[0, 1, 2, 3].map((row) => (
            <div key={row} className="flex h-10 items-center gap-3 border-t border-line first:border-t-0">
              <SkeletonBlock className="h-3" style={{ width: `${46 - row * 6}%` }} />
              <span className="flex-1" />
              <SkeletonBlock className="h-2.5 w-24" />
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

/** One pool: a small-caps disclosure header (count, manual / archived tags) over its label rows. */
function PoolGroup({
  pool,
  labels,
  mergedNames,
  pending,
  error,
  forceOpen,
}: {
  pool: LabelPoolOut;
  labels: LabelOut[];
  /** Label names of the pool, to say what a merged label went into. */
  mergedNames: ReadonlyMap<string, string>;
  pending: boolean;
  error: Error | null;
  /** A filter is active: matching pools show their matches. */
  forceOpen: boolean;
}) {
  const [remembered, setRemembered] = useState(() => readRememberedOpen(MEMORY_SCOPE, pool.id) ?? true);
  const open = forceOpen || remembered;
  const sectionRef = useRef<HTMLElement>(null);
  const flip = useFlip();
  const listId = useId();

  const toggle = () => {
    const section = sectionRef.current;
    if (section !== null) {
      flip.capture(followingElements(section, flipScopeOf(section)), { duration: open ? DURATION.base : DURATION.unfold });
    }
    rememberOpen(MEMORY_SCOPE, pool.id, !open);
    setRemembered(!open);
  };

  // Filtering: the matches; archived pools: what is listed; else the pool's own count.
  const count = forceOpen || pool.archived_at != null ? labels.length : pool.label_count;
  return (
    <section ref={sectionRef} aria-label={`Pool ${pool.name}`} className="mt-7 first:mt-4">
      <div className="flex items-center gap-2 pb-1.5">
        <h2 className="caps m-0">
          <button
            type="button"
            aria-expanded={open}
            aria-controls={open ? listId : undefined}
            disabled={forceOpen}
            onClick={toggle}
            title={[pool.description, `at most ${pool.max_labels_per_paper} per paper`, `v${pool.version}`]
              .filter((part) => part != null && part !== "")
              .join(" · ")}
            className="-ml-1 inline-flex items-center gap-1 rounded-xs py-0.5 pr-1 pl-0.5 uppercase outline-none hover:text-ink focus-visible:ring-2 focus-visible:ring-ring/60 disabled:cursor-default"
          >
            <ChevronRight
              aria-hidden
              strokeWidth={2}
              className={cn(
                "size-3 text-ink-3 transition-transform duration-(--duration-base) ease-out motion-reduce:transition-none",
                open && "rotate-90",
              )}
            />
            {pool.name}
          </button>
        </h2>
        <span className="text-xs text-ink-2 tabular-nums">{count}</span>
        {!pool.auto_label && (
          <span className={TAG} title="Manual pool: the LLM never assigns or creates these labels — only you do">
            manual
          </span>
        )}
        {pool.archived_at != null && <span className={TAG}>archived</span>}
      </div>
      {open && (
        <div
          id={listId}
          className="motion-safe:animate-in motion-safe:fade-in-0 motion-safe:slide-in-from-top-1 motion-safe:duration-(--duration-unfold)"
        >
          {pending ? (
            <div aria-hidden className="flex flex-col motion-safe:animate-pulse">
              {[0, 1].map((row) => (
                <div key={row} className="flex h-10 items-center border-t border-line first:border-t-0">
                  <SkeletonBlock className="h-3" style={{ width: `${40 - row * 8}%` }} />
                </div>
              ))}
            </div>
          ) : error !== null ? (
            <p role="alert" className="py-2.5 text-[0.8125rem] text-danger">
              Could not load the labels of this pool. {error.message}
            </p>
          ) : labels.length === 0 ? (
            <p className="py-2.5 text-[0.8125rem] text-ink-2">
              {pool.auto_label
                ? "No labels yet — they appear as papers are labelled."
                : "No labels yet — add them from a paper's Labels section."}
            </p>
          ) : (
            <ul aria-label={`${pool.name} labels`} className="flex flex-col">
              {labels.map((label) => (
                <LabelRow
                  key={label.id}
                  label={label}
                  mergedInto={label.merged_into != null ? (mergedNames.get(label.merged_into) ?? null) : null}
                />
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}

/** The "recently created labels" feed (design §6.5c): LLM-created ones marked, with the paper that created them. */
function RecentFeed({
  query,
  needle,
  pools,
}: {
  query: ReturnType<typeof useRecentLabels>;
  needle: string;
  pools: readonly LabelPoolOut[];
}) {
  const [expanded, setExpanded] = useState(false);
  const items = useMemo(() => query.data?.pages.flatMap((page) => page.items) ?? [], [query.data]);
  const live = items.filter((label) => label.merged_into == null);
  const matching = needle === "" ? live : live.filter((label) => labelHaystack(label).includes(needle));
  if (query.isPending) {
    return (
      <div aria-hidden className="mt-4 flex flex-col gap-2 motion-safe:animate-pulse">
        <SkeletonBlock className="h-3 w-32" />
        <SkeletonBlock className="h-3 w-80 max-w-full" />
      </div>
    );
  }
  if (query.isError || matching.length === 0) return null;
  const shown = matching.slice(0, expanded ? RECENT_MAX : RECENT_SHOWN);
  const more = Math.min(matching.length, RECENT_MAX) - shown.length;
  const poolName = new Map(pools.map((pool) => [pool.id, pool.name]));
  return (
    <section aria-label="Recently created labels" className="mt-4">
      <h2 className="caps mb-1.5">Recently created</h2>
      <ul className="flex flex-col gap-1.5 text-[0.8125rem] leading-[19px]">
        {shown.map((label) => (
          <RecentLabelItem key={label.id} label={label} poolName={poolName.get(label.pool_id) ?? null} />
        ))}
      </ul>
      {(more > 0 || expanded) && matching.length > RECENT_SHOWN && (
        <button type="button" className={cn(LINK, "mt-1.5 text-xs")} onClick={() => setExpanded((value) => !value)}>
          {expanded ? "Show fewer" : `Show ${more} more`}
        </button>
      )}
    </section>
  );
}

/** The paper that created an LLM label, for the recent feed ("by LLM from …"). */
function useCreatingPaper(paperId: string | null) {
  return useQuery({
    queryKey: queryKeys.papers.detail(paperId ?? "none"),
    enabled: paperId != null,
    staleTime: 60_000,
    queryFn: async (): Promise<PaperDetail> => {
      const { data, error, response } = await api.GET("/api/v1/papers/{paper_id}", {
        params: { path: { paper_id: paperId as string } },
      });
      if (error !== undefined || data === undefined) throw new ApiRequestError(error, response.status);
      return data;
    },
  });
}

/** "Freehand: The Bitter Lesson…" → "Freehand"; long titles cut at a word near 48 characters. */
function shortTitle(title: string): string {
  const head = title.split(/:\s/)[0] ?? title;
  if (head.length <= 48) return head;
  const cut = head.slice(0, 48);
  return `${cut.slice(0, Math.max(cut.lastIndexOf(" "), 24))}…`;
}

function RecentLabelItem({ label, poolName }: { label: LabelOut; poolName: string | null }) {
  const creatingPaper = useCreatingPaper(label.created_from_paper_id ?? null);
  const paper = label.created_from_paper_id != null ? (creatingPaper.data ?? null) : null;
  const llm = label.created_by === "llm";
  return (
    <li className="flex min-w-0 items-baseline gap-2">
      <span
        aria-hidden
        className={cn("inline-block size-[7px] shrink-0 translate-y-[-1px] rounded-full", llm ? "bg-accent-text" : "bg-ink-3")}
      />
      <span className="min-w-0 truncate">
        <Link
          to="/labels/$labelId"
          params={{ labelId: label.id }}
          className="font-semibold text-ink underline-offset-2 outline-none hover:underline focus-visible:underline"
        >
          {label.name}
        </Link>
        <span className="text-ink-2">
          {poolName !== null && ` · ${poolName}`} · by {llm ? "LLM" : "you"}
          {label.created_from_paper_id != null && " from "}
        </span>
        {label.created_from_paper_id != null && (
          <Link
            to="/papers/$paperId"
            params={{ paperId: label.created_from_paper_id }}
            className={LINK}
            title={paper?.title ?? undefined}
          >
            {paper?.title != null ? shortTitle(paper.title) : "a paper"}
          </Link>
        )}
        <span className="text-ink-2"> · {formatAgo(label.created_at)}</span>
      </span>
    </li>
  );
}
