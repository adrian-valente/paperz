/**
 * Labels overview (`/labels`; slide 09's "All labels"; design §9.1/§9.5):
 *
 *   Labels  111                                             [+ New label]
 *   ( Filter names, aliases )            (By usage | By name)
 *   RECENTLY CREATED  ● Minimal Agent Harnesses · by LLM from Freehand
 *   ● Agent Harness        6   agent scaffold   3   Review · 3 days ago   LLM
 *
 * One flat list of the whole vocabulary (`GET /labels?q=&sort=usage|name`), each row opening
 * its page (`LabelRow`): name and aliases, paper count, a short description, the review page's
 * state. The filter matches names and aliases server-side; the sort is usage (paper count) or
 * name. Long lists are windowed like the library's. "New label" is the one primary action;
 * the Labelling settings (guidance, budget, backfill) live under Settings → Administration.
 * SSE `label.created` invalidates `["labels"]`, so new labels appear live; review states follow
 * `review.updated` and builds started here (`review-build-store`).
 */

import { Link } from "@tanstack/react-router";
import { Plus, Search, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import { CreateLabelDialog } from "@/components/labels/label-dialogs";
import { LabelRow } from "@/components/labels/label-row";
import {
  useLabels,
  useLabelsItems,
  useRecentLabels,
  type LabelOut,
  type LabelSort,
} from "@/components/labels/use-labels";
import { LINK } from "@/components/papers/paper-ui";
import { ApiRequestError, type PaperDetail } from "@/components/papers/use-papers";
import { SegmentedControl } from "@/components/primitives/segmented-control";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { useWindowedList } from "@/components/primitives/use-windowed-list";
import { useReviewBuildLive } from "@/components/reviews/review-build-store";
import { formatAgo } from "@/components/reviews/review-time";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { useSession } from "@/lib/auth";
import { queryKeys } from "@/lib/query-keys";
import { useQuery } from "@tanstack/react-query";
import { cn } from "@/lib/utils";

/** The overview's rows are 40 px tall (`h-10`), like the label page's rows. */
const LABEL_ROW_HEIGHT = 40;
/** Load the next page when the window comes this close to the end of the loaded items. */
const PREFETCH_ROWS = 10;
/** Recently created labels shown before "Show more". */
const RECENT_SHOWN = 3;
const RECENT_MAX = 10;

const SORTS: readonly { value: LabelSort; label: string }[] = [
  { value: "usage", label: "By usage" },
  { value: "name", label: "By name" },
];

export function LabelsPage() {
  useReviewBuildLive();
  const recent = useRecentLabels();
  const { data: user } = useSession();
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<LabelSort>("name");
  const [createOpen, setCreateOpen] = useState(false);

  const labelsQuery = useLabels({ q: query.trim(), sort });
  const labels = useLabelsItems(labelsQuery);
  const total = labelsQuery.data?.pages[0]?.total ?? labels.length;

  // Windowed like the library's list; the next page loads when the window nears its end.
  const list = useWindowedList({ count: labels.length, rowHeight: LABEL_ROW_HEIGHT });
  const listRef = list.listProps.ref;
  const setListRef = useCallback(
    (element: HTMLElement | null) => {
      listRef(element);
    },
    [listRef],
  );
  const lastRendered = list.rows.length > 0 ? (list.rows[list.rows.length - 1]?.index ?? 0) : 0;
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = labelsQuery;
  useEffect(() => {
    if (!hasNextPage || isFetchingNextPage) return;
    if (lastRendered >= labels.length - PREFETCH_ROWS) void fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, lastRendered, labels.length, fetchNextPage]);

  const needle = query.trim().toLowerCase();
  const noMatch = needle !== "" && !labelsQuery.isPending && labels.length === 0;

  let content;
  if (labelsQuery.isPending) {
    content = <OverviewSkeleton />;
  } else if (labelsQuery.isError) {
    content = (
      <div role="alert" className="flex flex-wrap items-center gap-3 rounded-lg bg-danger-soft px-4 py-3 text-[0.8125rem] text-danger">
        <span>
          <span className="font-semibold">Could not load the labels.</span>{" "}
          {labelsQuery.error instanceof Error ? labelsQuery.error.message : ""}
        </span>
        <Button variant="outline" size="sm" className="ml-auto h-7" onClick={() => void labelsQuery.refetch()}>
          Try again
        </Button>
      </div>
    );
  } else {
    content = (
      <>
        <RecentFeed query={recent} needle={needle} />
        {noMatch && (
          <p className="pt-8 text-[0.84375rem] text-ink-2">
            No label matches “{query.trim()}”.{" "}
            <button type="button" className={LINK} onClick={() => setQuery("")}>
              Clear the filter
            </button>
          </p>
        )}
        {labels.length > 0 && (
          <div
            role="list"
            aria-label="All labels"
            style={list.listProps.style}
            ref={setListRef}
            className="relative"
          >
            {list.rows.map(({ index }) => {
              const label = labels[index];
              if (label === undefined) return null;
              return (
                <div key={label.id} role="listitem" style={list.getRowProps(index).style}>
                  <LabelRow label={label} />
                </div>
              );
            })}
          </div>
        )}
        {!labelsQuery.isPending && labels.length === 0 && !noMatch && (
          <div className="flex max-w-[60ch] flex-col items-start gap-3 pt-10 pb-10 text-sm text-ink-2">
            <h2 className="font-serif text-lead text-ink">No labels yet</h2>
            <p>
              Labels form one vocabulary, labelled by the LLM as papers are analyzed and editable by
              you. Once a paper is labelled, its labels appear here.
            </p>
          </div>
        )}
      </>
    );
  }

  return (
    <section className="mx-auto flex w-full max-w-(--width-column) flex-col pt-2 pb-10">
      <header className="flex items-end gap-3 pb-[18px]">
        <h1 className="font-serif text-page font-semibold tracking-[-0.01em] text-ink">Labels</h1>
        <span className="pb-1 text-sm whitespace-nowrap text-ink-2" data-testid="labels-summary">
          {labelsQuery.data !== undefined && `${total} label${total === 1 ? "" : "s"}`}
        </span>
        <span className="flex-1" />
        <Button type="button" onClick={() => setCreateOpen(true)}>
          <Plus aria-hidden className="size-4" />
          New label
        </Button>
      </header>
      <div className="flex items-center gap-3 pb-3">
        <label className="flex h-[30px] min-w-0 flex-1 items-center gap-2 rounded-full bg-surface-2 px-2.5 text-[0.8125rem] text-ink-2 focus-within:ring-2 focus-within:ring-ring/60">
          <Search aria-hidden className="size-3.5 shrink-0" />
          <input
            type="search"
            aria-label="Filter labels"
            placeholder="Filter names and aliases"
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
        <SegmentedControl
          aria-label="Sort labels"
          value={sort}
          onValueChange={setSort}
          options={SORTS.map((option) => ({ value: option.value, label: option.label }))}
        />
      </div>
      {user?.role === "admin" && (
        <p className="pb-3 text-[0.8125rem] text-ink-2">
          <Link to="/admin/labels" className={LINK}>
            Labelling settings
          </Link>{" "}
          — the guidance, the per-paper budget and “Label existing papers”.
        </p>
      )}
      {content}
      <CreateLabelDialog open={createOpen} onOpenChange={setCreateOpen} />
    </section>
  );
}

function OverviewSkeleton() {
  return (
    <div role="status" aria-label="Loading labels" aria-busy className="flex flex-col motion-safe:animate-pulse">
      {[0, 1, 2, 3, 4, 5].map((row) => (
        <div key={row} className="flex h-10 items-center gap-3 border-t border-line first:border-t-0">
          <SkeletonBlock className="h-3" style={{ width: `${46 - row * 4}%` }} />
          <span className="flex-1" />
          <SkeletonBlock className="h-2.5 w-24" />
        </div>
      ))}
    </div>
  );
}

/** The "recently created labels" feed (design §6.5c): LLM-created ones marked, with the paper that created them. */
function RecentFeed({
  query,
  needle,
}: {
  query: ReturnType<typeof useRecentLabels>;
  needle: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const items = useMemo(() => query.data?.pages.flatMap((page) => page.items) ?? [], [query.data]);
  const live = items.filter((label) => label.merged_into == null);
  const matching = needle === "" ? live : live.filter((label) => labelHaystack(label).includes(needle));
  if (query.isPending) {
    return (
      <div aria-hidden className="mb-4 flex flex-col gap-2 motion-safe:animate-pulse">
        <SkeletonBlock className="h-3 w-32" />
        <SkeletonBlock className="h-3 w-80 max-w-full" />
      </div>
    );
  }
  if (query.isError || matching.length === 0) return null;
  const shown = matching.slice(0, expanded ? RECENT_MAX : RECENT_SHOWN);
  const more = Math.min(matching.length, RECENT_MAX) - shown.length;
  return (
    <section aria-label="Recently created labels" className="mb-4">
      <h2 className="caps mb-1.5">Recently created</h2>
      <ul className="flex flex-col gap-1.5 text-[0.8125rem] leading-[19px]">
        {shown.map((label) => (
          <RecentLabelItem key={label.id} label={label} />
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

/** Lowercased haystack of a label for the filter box: name, aliases, description. */
function labelHaystack(label: LabelOut): string {
  return [label.name, ...(label.aliases ?? []), label.description ?? ""].join("\n").toLowerCase();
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

function RecentLabelItem({ label }: { label: LabelOut }) {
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
          {" "}· by {llm ? "LLM" : "you"}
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
