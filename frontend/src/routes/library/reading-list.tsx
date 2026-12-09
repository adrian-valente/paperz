/**
 * The A5 reading list (slides 02, 03, 13), shared by the library and the Needs PDF page: fixed
 * 60 px entries (paper rows, group headings, skeleton rows for the page being fetched) windowed
 * by `useWindowedList`, across every loaded page of the infinite query; the next page is fetched
 * when the rendered window nears the end. Live updates replace a row's content in place (rows
 * are keyed by paper id at a fixed offset), so nothing shifts. A paper that arrives in view (a
 * newly resolved one at the top of Today) does not make the rows below it jump: they glide to
 * their new offset from where they were (FLIP, transform only, slide 12) while it fades in. A
 * paper that arrives (or leaves) above the view, which the alphabetical and year orders make
 * common (follow-up S1), moves nothing on screen: the list keeps the first row the reader sees
 * where it was (the scroll position follows the change), and the new row waits above.
 *
 * Keyboard (slide 03): the paper rows are one roving tab stop (headings are skipped); ↑/↓,
 * Home/End and PageUp/PageDown move, Enter opens the paper, R reads it (when it has a PDF), G
 * opens its graph. Tab from a row reaches that row's own actions.
 *
 * Opening a paper from the list (a click on a link to it, Enter or R) records the list for the
 * paper page's J / K and back link (`rememberPaperList`): the loaded papers in display order, the
 * view's label and the current URL.
 */

import { useNavigate } from "@tanstack/react-router";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";

import {
  rememberOnPaperLinkClick,
  rememberPaperList,
  useCurrentHref,
} from "@/components/papers/paper-list-context";
import type { PaperListItem } from "@/components/papers/use-papers";
import {
  scrollByInstant,
  scrollContainerOf,
  scrollPaddingTopOf,
  viewportRect,
} from "@/components/primitives/dom";
import { SkeletonListRow } from "@/components/primitives/skeletons";
import { playFlip, type FlipSnapshot } from "@/components/primitives/use-flip";
import { useWindowedList } from "@/components/primitives/use-windowed-list";
import {
  buildEntries,
  nearestPaperIndex,
  papersCountLabel,
  type ReadingListEntry,
  type ReadingListGrouping,
} from "@/routes/library/reading-list-entries";
import { hasPdf, rowMetaId, rowTitleId } from "@/routes/library/reading-row-model";
import { DURATION, EASING } from "@/lib/motion";
import { cn } from "@/lib/utils";

/** Every entry's height (`--height-list-row`). */
export const READING_LIST_ROW_HEIGHT = 60;
/** Fetch the next page when the rendered window reaches this close to the end. */
const PREFETCH_ROWS = 12;
/** Live arrivals move the rows on screen by a row or two (a day heading); a longer move is a new
 * order (a sort), where rows are simply replaced. */
const MAX_GLIDE_ROWS = 4;

export interface ReadingListRowContext {
  /** This row is the list's tab stop (its inner actions are tabbable). */
  tabbable: boolean;
}

export interface ReadingListProps {
  items: readonly PaperListItem[];
  /** The list's accessible name. */
  label: string;
  /** What the paper page's back link says when a paper is opened from here ("All papers"). */
  backLabel: string;
  /** The headings: the order's groups (day, year, letter), or none (the default). */
  grouping?: ReadingListGrouping;
  /** Shorthand for `grouping="day"` (`false`: no headings); `grouping` wins when both are given. */
  groupByDay?: boolean;
  /** What the list shows (its filters and order): rows never glide or hold their place across a
   * change of view, only across live updates of the same view. */
  viewKey?: string;
  hasNextPage: boolean;
  isFetchingNextPage: boolean;
  /** The last next-page fetch failed: stop fetching and offer a retry. */
  nextPageError?: boolean;
  fetchNextPage: () => void;
  renderRow: (item: PaperListItem, context: ReadingListRowContext) => ReactNode;
  /** Shown dimmed while the previous filter's rows stand in for the new ones. */
  dimmed?: boolean;
  /** The clock for "Today" / "Yesterday" (tests); default: when the list mounts. */
  now?: Date;
}

/** The nearest paper entry to `index`, preferring `direction`. */
function snapToPaper(entries: readonly ReadingListEntry[], index: number, direction: 1 | -1): number {
  const preferred = nearestPaperIndex(entries, index, direction);
  return preferred !== -1 ? preferred : nearestPaperIndex(entries, index, direction === 1 ? -1 : 1);
}

/** Where the rows were at the last render of a view, to move them smoothly on the next. */
interface Placement {
  /** The rendered entries' offsets (list coordinates), by key. */
  tops: Map<string, number>;
  /** Every entry's key (rendered or not), to tell an arrival from a row scrolled into view. */
  keys: ReadonlySet<string>;
  entries: readonly ReadingListEntry[];
  grouping: ReadingListGrouping;
  viewKey: string | undefined;
}

/**
 * The scroll change that keeps the reader's first visible row in place across an update of
 * the same view, or 0: when the reader is at the top of the list, when that row is gone, or when
 * a new row lands in view (it glides in instead).
 */
function holdPlace(
  listElement: HTMLElement,
  previous: Placement,
  entries: readonly ReadingListEntry[],
  tops: ReadonlyMap<string, number>,
): number {
  const container = scrollContainerOf(listElement);
  const visibleTop =
    viewportRect(container).top + scrollPaddingTopOf(container) - listElement.getBoundingClientRect().top;
  if (visibleTop <= 0) return 0;
  let anchor: string | null = null;
  let anchorTop = Infinity;
  for (const [key, top] of previous.tops) {
    if (top >= visibleTop && top < anchorTop) {
      anchor = key;
      anchorTop = top;
    }
  }
  if (anchor === null) return 0;
  const index = entries.findIndex((entry) => entry.key === anchor);
  if (index === -1) return 0;
  const shift = index * READING_LIST_ROW_HEIGHT - anchorTop;
  if (shift === 0) return 0;
  for (const [key, top] of tops) {
    if (!previous.keys.has(key) && top >= visibleTop) return 0;
  }
  return shift;
}

export function ReadingList({
  items,
  label,
  backLabel,
  grouping: groupingProp,
  groupByDay = false,
  viewKey,
  hasNextPage,
  isFetchingNextPage,
  nextPageError = false,
  fetchNextPage,
  renderRow,
  dimmed = false,
  now: nowProp,
}: ReadingListProps) {
  const [mountedAt] = useState(() => new Date());
  const now = nowProp ?? mountedAt;
  const grouping = groupingProp ?? (groupByDay ? "day" : "none");
  const entries = useMemo(
    () => buildEntries(items, { grouping, hasMore: hasNextPage, now }),
    [items, grouping, hasNextPage, now],
  );
  const entryKeys = useMemo(() => new Set(entries.map((entry) => entry.key)), [entries]);
  const list = useWindowedList({ count: entries.length, rowHeight: READING_LIST_ROW_HEIGHT });
  const [listElement, setListElement] = useState<HTMLElement | null>(null);

  // Rows that change offset between two renders of the same view (entries inserted or removed
  // above them) glide from where they were; the rows that appear meanwhile fade in. A change
  // above the view moves the scroll position with it instead (`holdPlace`).
  const placed = useRef<Placement | null>(null);
  useLayoutEffect(() => {
    if (listElement === null) return;
    const previous = placed.current;
    const tops = new Map<string, number>();
    const elements = new Map<string, HTMLElement>();
    for (const child of Array.from(listElement.children)) {
      if (!(child instanceof HTMLElement) || child.dataset.index === undefined) continue;
      const index = Number(child.dataset.index);
      const entry = entries[index];
      if (entry === undefined) continue;
      tops.set(entry.key, index * READING_LIST_ROW_HEIGHT);
      elements.set(entry.key, child);
    }
    placed.current = dimmed ? null : { tops, keys: entryKeys, entries, grouping, viewKey };
    if (previous === null || dimmed || previous.entries === entries) return;
    if (previous.grouping !== grouping || previous.viewKey !== viewKey) return;
    // A change above the view: the scroll position follows it and nothing on screen moves.
    const shift = holdPlace(listElement, previous, entries, tops);
    if (shift !== 0) {
      scrollByInstant(scrollContainerOf(listElement), shift);
      return;
    }
    const first: FlipSnapshot = new Map();
    const entering: HTMLElement[] = [];
    for (const [key, top] of tops) {
      const element = elements.get(key);
      const before = previous.tops.get(key);
      if (element === undefined) continue;
      if (before === undefined) {
        entering.push(element);
        continue;
      }
      const delta = before - top;
      if (delta === 0 || Math.abs(delta) > MAX_GLIDE_ROWS * READING_LIST_ROW_HEIGHT) continue;
      // Where it was on screen: its new place moved back by the change of offset.
      const now = element.getBoundingClientRect();
      first.set(element, new DOMRect(now.x, now.y + delta, now.width, now.height));
    }
    if (playFlip(first).length === 0) return;
    for (const element of entering) {
      if (typeof element.animate === "function") {
        element.animate([{ opacity: 0 }, { opacity: 1 }], { duration: DURATION.unfold, easing: EASING.out });
      }
    }
  });
  const navigate = useNavigate();
  const listRef = list.listProps.ref;
  const setRef = useCallback(
    (element: HTMLElement | null) => {
      setListElement(element);
      listRef(element);
    },
    [listRef],
  );

  const href = useCurrentHref();
  const paperListContext = () => ({
    ids: entries.flatMap((entry) => (entry.kind === "paper" ? [entry.item.id] : [])),
    label: backLabel,
    href,
  });

  const tabStop = snapToPaper(entries, list.activeIndex, 1);
  const firstPending = entries.findIndex((entry) => entry.kind === "pending");

  // Fetch the next page as the window nears the end (not after a failure: the retry row asks).
  const lastRendered = list.rows.reduce((last, row) => Math.max(last, row.index), -1);
  useEffect(() => {
    if (!hasNextPage || isFetchingNextPage || nextPageError) return;
    if (lastRendered >= entries.length - PREFETCH_ROWS) fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, nextPageError, lastRendered, entries.length, fetchNextPage]);

  const pageSize = (): number =>
    listElement === null
      ? 10
      : Math.max(
          1,
          Math.floor(viewportRect(scrollContainerOf(listElement)).height / READING_LIST_ROW_HEIGHT) - 1,
        );

  const onKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    const target = event.target;
    // Only when a row itself has focus: its inner links keep their own keys.
    if (!(target instanceof HTMLElement) || !target.hasAttribute("data-index")) return;
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const current = Number(target.getAttribute("data-index"));
    const entry = entries[current];
    if (entry?.kind !== "paper") return;
    const paperId = entry.item.id;
    switch (event.key) {
      case "Enter":
        event.preventDefault();
        rememberPaperList(paperListContext());
        void navigate({ to: "/papers/$paperId", params: { paperId } });
        return;
      case "r":
      case "R":
        if (!hasPdf(entry.item)) return;
        event.preventDefault();
        rememberPaperList(paperListContext());
        void navigate({ to: "/papers/$paperId/read", params: { paperId } });
        return;
      case "g":
      case "G":
        event.preventDefault();
        void navigate({ to: "/graph", search: { center: paperId, hops: 1 } });
        return;
    }
    const last = entries.length - 1;
    const targets: Record<string, () => number> = {
      ArrowDown: () => nearestPaperIndex(entries, current + 1, 1),
      ArrowUp: () => nearestPaperIndex(entries, current - 1, -1),
      Home: () => snapToPaper(entries, 0, 1),
      End: () => snapToPaper(entries, last, -1),
      PageDown: () => snapToPaper(entries, Math.min(last, current + pageSize()), -1),
      PageUp: () => snapToPaper(entries, Math.max(0, current - pageSize()), 1),
    };
    const move = targets[event.key];
    if (move === undefined) return;
    event.preventDefault();
    const next = move();
    if (next !== -1 && next !== current) list.focusIndex(next);
  };

  return (
    <div
      role="list"
      aria-label={label}
      ref={setRef}
      style={list.listProps.style}
      onKeyDown={onKeyDown}
      onClickCapture={rememberOnPaperLinkClick(paperListContext)}
      className={cn(
        "transition-opacity duration-(--duration-fast)",
        dimmed && "opacity-55",
      )}
      aria-busy={dimmed || undefined}
    >
      {list.rows.map(({ index }) => {
        const entry = entries[index];
        if (entry === undefined) return null;
        const rowProps = list.getRowProps(index);
        const { style } = rowProps;
        if (entry.kind === "group") {
          return (
            <div
              key={entry.key}
              role="listitem"
              data-index={index}
              style={style}
              className="flex items-end gap-2.5 border-b border-line px-1 pb-1.5"
            >
              <h3 className="text-sm font-semibold text-ink" aria-label={entry.spokenLabel}>
                {entry.label}
              </h3>
              <span className="text-xs text-ink-2">{papersCountLabel(entry.count, entry.partial)}</span>
            </div>
          );
        }
        if (entry.kind === "pending") {
          const first = index === firstPending;
          return (
            <div
              key={entry.key}
              role="listitem"
              data-index={index}
              style={style}
              aria-label={first && !nextPageError ? "Loading more papers" : undefined}
              aria-hidden={!first || undefined}
            >
              {first && nextPageError ? (
                <div className="flex h-full items-center gap-3 border-b border-line px-1 text-sm text-ink-2">
                  Could not load more papers.
                  <button
                    type="button"
                    onClick={fetchNextPage}
                    className="font-medium text-accent-text underline-offset-4 outline-none hover:underline focus-visible:underline"
                  >
                    Try again
                  </button>
                </div>
              ) : (
                <SkeletonListRow index={index} className="motion-safe:animate-pulse" />
              )}
            </div>
          );
        }
        const tabbable = index === tabStop;
        return (
          <div
            key={entry.key}
            role="listitem"
            data-index={index}
            data-status={entry.item.status}
            style={style}
            tabIndex={tabbable ? 0 : -1}
            onFocus={rowProps.onFocus}
            aria-labelledby={rowTitleId(entry.item.id)}
            aria-describedby={rowMetaId(entry.item.id)}
            className="group/row isolate outline-none hover:z-[1] focus-visible:z-[1]"
          >
            {renderRow(entry.item, { tabbable })}
          </div>
        );
      })}
    </div>
  );
}
