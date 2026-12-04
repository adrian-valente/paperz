/**
 * Selection geometry → normalized annotation rects (planning T47; contracts/annotations.py).
 *
 * The viewer reports a text selection as `clientRects` in CSS pixels of the *zoomed* page plus
 * the page's bounding rect (`TextSelectionInfo` in `components/reader/reader-types.ts`). An
 * annotation stores `rects` normalized to the page box at rotation 0 — `x0, y0, x1, y1` in
 * `[0, 1]`, origin top-left — so a highlight is drawn at the same place at any zoom level.
 *
 * Conversion rules:
 * - normalize by the page rect (`(x - pageRect.left) / pageRect.width`, …), so any zoom works;
 * - clip to `[0, 1]` (a rect reaching past the page edge is cut at the edge);
 * - drop empty / zero-area rects (and rects fully outside the page, which clip to zero area);
 * - merge rects on the same text line (overlapping vertical extent + small horizontal gap) into
 *   one rect per line, keeping reading order — a selection across the column gap of a two-column
 *   layout keeps separate rects, because the gap is much wider than a word space;
 * - cap at `MAX_RECTS` (the contract limit), keeping the first rects in reading order.
 */

/** Minimal shape of a `DOMRect` (structural, so tests can pass plain objects). */
export interface ClientRectLike {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

/** Minimal shape of the page's bounding rect. */
export interface PageRectLike {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** One rectangle as fractions of the page box (the API's `NormalizedRect`). */
export interface NormalizedRect {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

/** Maximum number of rects per annotation — `MAX_RECTS` in `backend/paperz/contracts/annotations.py`. */
export const MAX_RECTS = 200;

/**
 * Input cap before merging: one page's selection yields at most a few thousand line-fragment
 * rects (browsers report one per line box, a few more for split inline elements), and the output
 * keeps only the first `MAX_RECTS` anyway — so a select-all on a long page stays fast.
 */
const MERGE_INPUT_CAP = 4_000;

/**
 * How many trailing merged rects to scan for a same-line merge. The input is in reading order, so
 * merge candidates sit at the end of the merged list; the window bounds the absorb loop.
 */
const MERGE_SCAN_WINDOW = 512;

/** Area below which a normalized rect counts as empty. */
const AREA_EPS = 1e-9;

/**
 * Two rects are on the same text line when their vertical extents overlap by more than this
 * fraction of the shorter rect's height (tolerates slightly taller rects, e.g. a drop cap).
 */
const SAME_LINE_OVERLAP = 0.5;

/**
 * Horizontal gap, as a fraction of the page width, below which two same-line rects merge into
 * one — a word space. The gutter of a two-column layout is far wider, so a selection spanning
 * both columns stays two rects.
 */
const MERGE_GAP_FRACTION = 0.02;

function clamp01(value: number): number {
  if (value < 0) return 0;
  if (value > 1) return 1;
  return value;
}

/** Vertical overlap of two rects as a fraction of the shorter one's height. */
function verticalOverlap(a: NormalizedRect, b: NormalizedRect): number {
  const overlap = Math.min(a.y1, b.y1) - Math.max(a.y0, b.y0);
  const shorter = Math.min(a.y1 - a.y0, b.y1 - b.y0);
  return shorter > 0 ? overlap / shorter : 0;
}

/** Horizontal gap between two rects in normalized units (negative when they overlap). */
function horizontalGap(a: NormalizedRect, b: NormalizedRect): number {
  return Math.max(a.x0, b.x0) - Math.min(a.x1, b.x1);
}

function union(a: NormalizedRect, b: NormalizedRect): NormalizedRect {
  return {
    x0: Math.min(a.x0, b.x0),
    y0: Math.min(a.y0, b.y0),
    x1: Math.max(a.x1, b.x1),
    y1: Math.max(a.y1, b.y1),
  };
}

function sameLine(a: NormalizedRect, b: NormalizedRect): boolean {
  return verticalOverlap(a, b) > SAME_LINE_OVERLAP;
}

/**
 * Merge rects that sit on the same text line with at most a word space between them, into one
 * rect per line. Input must be in reading order; the output is re-sorted in reading order.
 */
function mergeSameLine(rects: NormalizedRect[]): NormalizedRect[] {
  const merged: NormalizedRect[] = [];
  for (const rect of rects) {
    let current = rect;
    // A merge can make `current` adjacent to another rect, so keep absorbing while it does.
    let absorbed = true;
    while (absorbed) {
      absorbed = false;
      // Scan from the end (reading order): same-line candidates are there.
      const start = Math.max(0, merged.length - MERGE_SCAN_WINDOW);
      for (let i = merged.length - 1; i >= start; i -= 1) {
        const candidate = merged[i];
        if (candidate != null && sameLine(candidate, current) && horizontalGap(candidate, current) <= MERGE_GAP_FRACTION) {
          current = union(candidate, current);
          merged.splice(i, 1);
          absorbed = true;
          break;
        }
      }
    }
    merged.push(current);
  }
  return merged.sort((a, b) => a.y0 - b.y0 || a.x0 - b.x0);
}

/**
 * Convert the selection's client rects (CSS px of the zoomed page) to normalized page rects.
 * See the module docstring for the rules. Returns at most `MAX_RECTS` rects, in reading order.
 *
 * Degenerate inputs never produce NaN: a page rect with a non-finite or non-positive size yields
 * `[]`, and any client rect with a NaN coordinate (or one that normalizes to NaN, e.g. a NaN page
 * origin) is dropped. ±Infinity client coordinates are clamped to the page box. (The contract's
 * `NormalizedRect` bounds reject NaN, so a NaN rect would 422 the create.)
 */
export function clientRectsToNormalized(rects: readonly ClientRectLike[], page: PageRectLike): NormalizedRect[] {
  if (
    !Number.isFinite(page.width) ||
    !Number.isFinite(page.height) ||
    page.width <= 0 ||
    page.height <= 0
  ) {
    return [];
  }
  const normalized: NormalizedRect[] = [];
  for (const rect of rects) {
    // Empty / zero-area in client px (collapsed range fragments); NaN coords are dropped here
    // (Infinity is fine — it clamps below).
    if ([rect.left, rect.top, rect.right, rect.bottom].some((value) => Number.isNaN(value))) continue;
    if (rect.right - rect.left <= 0 || rect.bottom - rect.top <= 0) continue;
    const x0 = clamp01((rect.left - page.left) / page.width);
    const x1 = clamp01((rect.right - page.left) / page.width);
    const y0 = clamp01((rect.top - page.top) / page.height);
    const y1 = clamp01((rect.bottom - page.top) / page.height);
    // Non-finite after normalization (e.g. a NaN page origin): drop instead of emitting NaN.
    if (!Number.isFinite(x0) || !Number.isFinite(y0) || !Number.isFinite(x1) || !Number.isFinite(y1)) continue;
    // Clipped to zero area: the rect lies fully outside the page.
    if ((x1 - x0) * (y1 - y0) <= AREA_EPS) continue;
    normalized.push({ x0, y0, x1, y1 });
  }
  // Reading order: top to bottom, then left to right.
  normalized.sort((a, b) => a.y0 - b.y0 || a.x0 - b.x0);
  return mergeSameLine(normalized.slice(0, MERGE_INPUT_CAP)).slice(0, MAX_RECTS);
}

/** Pixels of a normalized rect on a rendered page of `width` × `height` px (for the overlay). */
export function rectToPixels(
  rect: NormalizedRect,
  page: { width: number; height: number },
): { left: number; top: number; width: number; height: number } {
  return {
    left: rect.x0 * page.width,
    top: rect.y0 * page.height,
    width: (rect.x1 - rect.x0) * page.width,
    height: (rect.y1 - rect.y0) * page.height,
  };
}

/** The normalized y of an annotation's first rect — the scroll target when jumping to it. */
export function firstRectY0(rects: readonly NormalizedRect[]): number {
  if (rects.length === 0) return 0;
  return rects.reduce((min, rect) => Math.min(min, rect.y0), rects[0]?.y0 ?? 0);
}
