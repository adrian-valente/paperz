/**
 * Zoom and scroll geometry of the reader (planning T43) — pure functions, unit-tested. The page
 * stack is laid out vertically with a fixed gap between pages; every offset scales linearly with
 * the render scale, so zooming by `factor` multiplies all tops and heights by `factor`. Zoom
 * anchoring keeps the page at the top of the viewport and the relative offset within it fixed.
 */

/** Size of one page at scale 1 (`pdf.getPage(n).getViewport({ scale: 1 })`). */
export interface PageSize {
  width: number;
  height: number;
}

/** Layout of one page in the scroll stack, in px at the current scale. */
export interface PageLayoutEntry {
  /** Top offset from the top of the scroll content. */
  top: number;
  width: number;
  height: number;
}

export interface PageLayout {
  entries: PageLayoutEntry[];
  /** Total height of the scroll content, gap after the last page included. */
  totalHeight: number;
}

/** Lay out `sizes` (index 0 = page 1) at `scale` with `gap` px between pages. */
export function computePageLayout(sizes: PageSize[], scale: number, gap: number): PageLayout {
  const entries: PageLayoutEntry[] = [];
  let top = 0;
  for (const size of sizes) {
    entries.push({ top, width: size.width * scale, height: size.height * scale });
    top += size.height * scale + gap;
  }
  return { entries, totalHeight: top };
}

/** The scale at which the widest page is exactly `containerWidth` px wide ("fit width"). */
export function fitScale(containerWidth: number, sizes: PageSize[]): number {
  const widest = sizes.reduce((max, size) => Math.max(max, size.width), 0);
  if (widest <= 0 || containerWidth <= 0) return 1;
  return containerWidth / widest;
}

/** Zoom factor bounds and step (relative to fit width; 1 = fit width). */
export const ZOOM_MIN = 0.5;
export const ZOOM_MAX = 5;
export const ZOOM_STEP = 1.25;

export function clampZoom(zoom: number): number {
  return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, zoom));
}

export function zoomIn(zoom: number): number {
  return clampZoom(zoom * ZOOM_STEP);
}

export function zoomOut(zoom: number): number {
  return clampZoom(zoom / ZOOM_STEP);
}

/**
 * The 0-based index of the page at `scrollTop` (the last page whose top is at or above it), or
 * `entries.length - 1` when scrolled past the end, or `-1` when there are no pages.
 */
export function pageIndexAt(scrollTop: number, entries: PageLayoutEntry[]): number {
  if (entries.length === 0) return -1;
  let index = entries.length - 1;
  for (let i = 0; i < entries.length; i += 1) {
    const top = entries.at(i)?.top;
    if (top != null && top <= scrollTop) index = i;
    else break;
  }
  return index;
}

/**
 * The scroll position after zooming by `factor`, keeping the point `anchorOffset` px below
 * `scrollTop` (0: the top of the view; the reader passes the view's centre for the buttons and
 * keys, the cursor for a pinch) on the same spot of the same page: the page under it and the
 * relative offset within that page stay anchored. `entries` and `totalHeight` describe the layout
 * at the old scale; the result is clamped to the new scrollable range.
 */
export function zoomAnchoredScrollTop(
  scrollTop: number,
  entries: PageLayoutEntry[],
  totalHeight: number,
  factor: number,
  viewportHeight: number,
  anchorOffset = 0,
): number {
  const point = scrollTop + anchorOffset;
  const index = pageIndexAt(point, entries);
  if (index < 0) return 0;
  const entry = entries.at(index);
  if (entry == null) return 0;
  const fraction =
    entry.height > 0 ? Math.min(1, Math.max(0, (point - entry.top) / entry.height)) : 0;
  const maxScroll = Math.max(0, totalHeight * factor - viewportHeight);
  const anchored = entry.top * factor + fraction * entry.height * factor - anchorOffset;
  return Math.min(maxScroll, Math.max(0, anchored));
}
