/**
 * Hand-rolled windowing for long lists of fixed-height rows (library, references, cited-by,
 * search results, queue). No dependency.
 *
 *   const list = useWindowedList({ count: papers.length, rowHeight: 60 });
 *   <div role="list" aria-label="Papers" {...list.listProps}>
 *     {list.rows.map(({ index }) => (
 *       <div role="listitem" key={papers[index].id} {...list.getRowProps(index)}>…</div>
 *     ))}
 *   </div>
 *
 * - Works inside any scroll container: the nearest scrollable ancestor of the list (or the window),
 *   or `scrollElement` when given. The list can sit anywhere in it (content above it may change
 *   height); only the visible rows plus `overscan` on each side are rendered.
 * - Rows are absolutely positioned at `index * rowHeight` inside a box of `count * rowHeight`, so
 *   live updates never shift the layout.
 * - Keyboard: rows are a roving tab stop (one row has `tabIndex=0`). ArrowUp/ArrowDown, Home/End and
 *   PageUp/PageDown on a focused row move focus, scrolling the row into view first; the focused row
 *   stays rendered even when scrolled away, so focus is never lost.
 * - `scrollToIndex(index, { align })` scrolls a row into view (`auto` = only if needed).
 */

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
} from "react";

import { scrollByInstant, scrollContainerOf, scrollPaddingTopOf, viewportRect } from "@/components/primitives/dom";

export interface WindowedListOptions {
  count: number;
  /** Fixed row height in px (e.g. 60 for the library, 56 for references). */
  rowHeight: number;
  /** Rows rendered beyond each edge of the viewport; default 6. */
  overscan?: number;
  /** The scroll container; default: the list's nearest scrollable ancestor, else the window. */
  scrollElement?: HTMLElement | null;
  /** Space covered by sticky headers at the top of the scroll container, in px; the container's
   * own `scroll-padding-top` (the narrow window's sticky top bar) is added to it. */
  scrollPaddingTop?: number;
  /** Rows rendered before the first measurement; default 20. */
  initialRowCount?: number;
}

export interface WindowedRow {
  index: number;
  /** Offset from the top of the list, px. */
  top: number;
}

export type ScrollAlign = "auto" | "start" | "center" | "end";

export interface WindowedRowProps {
  "data-index": number;
  tabIndex: 0 | -1;
  style: CSSProperties;
  onFocus: () => void;
}

export interface WindowedList {
  /** Spread on the element that contains the rows. */
  listProps: {
    ref: (element: HTMLElement | null) => void;
    style: CSSProperties;
    onKeyDown: (event: KeyboardEvent<HTMLElement>) => void;
  };
  /** The rows to render, in index order. */
  rows: WindowedRow[];
  totalHeight: number;
  /** The roving-focus row. */
  activeIndex: number;
  setActiveIndex: (index: number) => void;
  getRowProps: (index: number) => WindowedRowProps;
  scrollToIndex: (index: number, options?: { align?: ScrollAlign }) => void;
  /** Moves the roving focus to a row (scrolling it into view) and focuses it. */
  focusIndex: (index: number) => void;
}

export interface RowRange {
  /** First rendered index (inclusive). */
  start: number;
  /** Last rendered index (inclusive); `end < start` when nothing is visible. */
  end: number;
}

/** The rows that intersect `[viewTop, viewBottom)` (list coordinates), plus `overscan`. */
export function computeRange(
  viewTop: number,
  viewBottom: number,
  count: number,
  rowHeight: number,
  overscan: number,
): RowRange {
  if (count <= 0 || rowHeight <= 0 || viewBottom <= 0 || viewTop >= count * rowHeight) {
    return { start: 0, end: Math.min(count, overscan) - 1 };
  }
  const first = Math.floor(Math.max(0, viewTop) / rowHeight);
  const last = Math.ceil(Math.min(viewBottom, count * rowHeight) / rowHeight) - 1;
  return { start: Math.max(0, first - overscan), end: Math.min(count - 1, last + overscan) };
}

/** The scroll delta that brings row `index` into view, 0 when already there (`auto`). */
export function scrollDeltaForRow(
  rowTop: number,
  rowHeight: number,
  viewportHeight: number,
  paddingTop: number,
  align: ScrollAlign,
): number {
  const top = rowTop - paddingTop;
  const bottom = rowTop + rowHeight - viewportHeight;
  switch (align) {
    case "start":
      return top;
    case "end":
      return bottom;
    case "center":
      return rowTop - paddingTop - (viewportHeight - paddingTop - rowHeight) / 2;
    case "auto":
      if (top < 0) return top;
      if (bottom > 0) return bottom;
      return 0;
  }
}

const schedule =
  typeof requestAnimationFrame === "function"
    ? (callback: () => void) => requestAnimationFrame(callback)
    : (callback: () => void) => setTimeout(callback, 16) as unknown as number;
const unschedule =
  typeof cancelAnimationFrame === "function"
    ? (handle: number) => cancelAnimationFrame(handle)
    : (handle: number) => clearTimeout(handle);

export function useWindowedList({
  count,
  rowHeight,
  overscan = 6,
  scrollElement,
  scrollPaddingTop = 0,
  initialRowCount = 20,
}: WindowedListOptions): WindowedList {
  const [listElement, setListElement] = useState<HTMLElement | null>(null);
  const [range, setRange] = useState<RowRange>(() => ({
    start: 0,
    end: Math.min(count, initialRowCount) - 1,
  }));
  const [activeIndexState, setActiveIndexState] = useState(0);
  const activeIndex = count === 0 ? 0 : Math.min(activeIndexState, count - 1);
  const pendingFocus = useRef<number | null>(null);

  const scroller = useCallback(
    (list: HTMLElement): HTMLElement | null =>
      scrollElement === undefined ? scrollContainerOf(list) : scrollElement,
    [scrollElement],
  );

  const measure = useCallback(() => {
    if (listElement === null) return;
    const viewport = viewportRect(scroller(listElement));
    const offset = listElement.getBoundingClientRect().top - viewport.top;
    const next = computeRange(-offset, viewport.height - offset, count, rowHeight, overscan);
    setRange((current) => (current.start === next.start && current.end === next.end ? current : next));
  }, [listElement, scroller, count, rowHeight, overscan]);

  // Measure before the first paint and whenever the inputs change: reading the layout and
  // storing the visible range before paint is what a layout effect is for (no flash of rows).
  useLayoutEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- layout measurement before paint
    measure();
  }, [measure]);

  // Re-measure on scroll and resize, at most once per frame.
  useEffect(() => {
    if (listElement === null) return;
    const container = scroller(listElement);
    let frame: number | null = null;
    const onChange = (): void => {
      if (frame !== null) return;
      frame = schedule(() => {
        frame = null;
        measure();
      });
    };
    const target: HTMLElement | Window = container ?? window;
    target.addEventListener("scroll", onChange, { passive: true });
    window.addEventListener("resize", onChange);
    const observer = typeof ResizeObserver === "function" ? new ResizeObserver(onChange) : null;
    if (container !== null) observer?.observe(container);
    observer?.observe(listElement);
    return () => {
      target.removeEventListener("scroll", onChange);
      window.removeEventListener("resize", onChange);
      observer?.disconnect();
      if (frame !== null) unschedule(frame);
    };
  }, [listElement, scroller, measure]);

  const scrollToIndex = useCallback(
    (index: number, options: { align?: ScrollAlign } = {}) => {
      if (listElement === null || count === 0) return;
      const clamped = Math.max(0, Math.min(count - 1, index));
      const container = scroller(listElement);
      const viewport = viewportRect(container);
      const rowTop = listElement.getBoundingClientRect().top - viewport.top + clamped * rowHeight;
      // The list's own sticky headers, plus what covers the container's top (the sticky top bar).
      const paddingTop = scrollPaddingTop + scrollPaddingTopOf(container);
      const delta = scrollDeltaForRow(rowTop, rowHeight, viewport.height, paddingTop, options.align ?? "auto");
      scrollByInstant(container, delta);
      if (delta !== 0) measure();
    },
    [listElement, count, scroller, rowHeight, scrollPaddingTop, measure],
  );

  const focusIndex = useCallback(
    (index: number) => {
      if (count === 0) return;
      const clamped = Math.max(0, Math.min(count - 1, index));
      setActiveIndexState(clamped);
      pendingFocus.current = clamped;
      scrollToIndex(clamped);
    },
    [count, scrollToIndex],
  );

  // Focus a row once it is rendered (after a keyboard move).
  useLayoutEffect(() => {
    const index = pendingFocus.current;
    if (index === null || listElement === null) return;
    const row = listElement.querySelector<HTMLElement>(`[data-index="${index}"]`);
    if (row === null) return;
    pendingFocus.current = null;
    row.focus({ preventScroll: true });
  });

  const onKeyDown = useCallback(
    (event: KeyboardEvent<HTMLElement>) => {
      // Only when a row itself has focus: inner controls keep their own keys.
      const target = event.target;
      if (!(target instanceof HTMLElement) || !target.hasAttribute("data-index")) return;
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const current = Number(target.getAttribute("data-index"));
      const page =
        listElement === null
          ? 10
          : Math.max(1, Math.floor(viewportRect(scroller(listElement)).height / rowHeight) - 1);
      const next: Record<string, number> = {
        ArrowDown: current + 1,
        ArrowUp: current - 1,
        Home: 0,
        End: count - 1,
        PageDown: current + page,
        PageUp: current - page,
      };
      const index = next[event.key];
      if (index === undefined) return;
      event.preventDefault();
      focusIndex(index);
    },
    [listElement, scroller, rowHeight, count, focusIndex],
  );

  const rows: WindowedRow[] = [];
  const end = Math.min(range.end, count - 1);
  for (let index = range.start; index <= end; index += 1) rows.push({ index, top: index * rowHeight });
  if (count > 0 && (activeIndex < range.start || activeIndex > end)) {
    const active = { index: activeIndex, top: activeIndex * rowHeight };
    if (activeIndex < range.start) rows.unshift(active);
    else rows.push(active);
  }

  const getRowProps = (index: number): WindowedRowProps => ({
    "data-index": index,
    tabIndex: index === activeIndex ? 0 : -1,
    style: { position: "absolute", top: index * rowHeight, left: 0, right: 0, height: rowHeight },
    onFocus: () => setActiveIndexState(index),
  });

  return {
    listProps: {
      ref: setListElement,
      style: { position: "relative", height: count * rowHeight },
      onKeyDown,
    },
    rows,
    totalHeight: count * rowHeight,
    activeIndex,
    setActiveIndex: setActiveIndexState,
    getRowProps,
    scrollToIndex,
    focusIndex,
  };
}
