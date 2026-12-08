/**
 * The opening viewport of a graph layout and the size its labels are drawn at. Pure, so vitest
 * checks them without a canvas.
 *
 * - `fitViewport`: the by-year lane layout opens fitted, the whole timeline in view (years
 *   included), inside the canvas minus what floats over it (the control capsule at the top, the
 *   zoom stack and counts at the bottom). When the whole timeline would need a zoom under
 *   `minZoom` (years closer than a readable pitch, a narrow window), it opens at `minZoom` on the
 *   ego centre instead, the rest a pan away. Computed from the planned positions so the layout
 *   animation and the viewport move together (one animation, not a fit followed by a pan).
 * - `labelScaleFor`: labels are drawn at no less than their designed size (12 px) at the zoom a
 *   layout opens with: below zoom 1 their size in model units grows by the inverse of the zoom,
 *   up to a cap. Zoomed out further, labels are hidden rather than shrunk (the stylesheet's
 *   `min-zoomed-font-size`), so a whole-library view shows no illegible text.
 * - `coveredInsets`: what floats over the canvas (the control capsule, the selected paper's sheet,
 *   the bottom sheet in a narrow window), as the band of each canvas edge it hides. Fits and
 *   centring happen in the canvas minus those bands, so nothing they show lands under a sheet.
 * - `revealPan` / `centerPan`: the pan that brings papers (the selected one, the ego centre) into
 *   that free area, or centres one there, at the current zoom.
 */

export interface Point {
  x: number;
  y: number;
}

export interface Insets {
  top: number;
  right: number;
  bottom: number;
  left: number;
}

/** A box in pixels (the canvas, or something floating over it, in the same coordinates). */
export interface Rect {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** A box in model coordinates (a node, its label). */
export interface Box {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

export const NO_INSETS: Insets = Object.freeze({ top: 0, right: 0, bottom: 0, left: 0 });

/** Per side, the larger of the insets. */
export function mergeInsets(...all: readonly Insets[]): Insets {
  return all.reduce<Insets>(
    (merged, insets) => ({
      top: Math.max(merged.top, insets.top),
      right: Math.max(merged.right, insets.right),
      bottom: Math.max(merged.bottom, insets.bottom),
      left: Math.max(merged.left, insets.left),
    }),
    NO_INSETS,
  );
}

export function sameInsets(a: Insets, b: Insets): boolean {
  return a.top === b.top && a.right === b.right && a.bottom === b.bottom && a.left === b.left;
}

/**
 * The canvas edge bands that `covers` hide, plus `gap`. Each cover is reduced to the one edge band
 * of the canvas that contains it and leaves the largest free area: a sheet floating at the right
 * becomes a right inset, a bottom sheet a bottom inset, the control capsule a top inset. Covers
 * outside the canvas are ignored; several covers on one edge keep the deepest band.
 */
export function coveredInsets(canvas: Rect, covers: readonly Rect[], gap = 0): Insets {
  const right = canvas.left + canvas.width;
  const bottom = canvas.top + canvas.height;
  let insets = NO_INSETS;
  for (const cover of covers) {
    const x1 = Math.max(canvas.left, cover.left);
    const x2 = Math.min(right, cover.left + cover.width);
    const y1 = Math.max(canvas.top, cover.top);
    const y2 = Math.min(bottom, cover.top + cover.height);
    if (x2 <= x1 || y2 <= y1) continue;
    const bands: { side: keyof Insets; size: number }[] = [
      { side: "bottom", size: bottom - y1 + gap },
      { side: "left", size: x2 - canvas.left + gap },
      { side: "right", size: right - x1 + gap },
    ];
    let best: { side: keyof Insets; size: number } = { side: "top", size: y2 - canvas.top + gap };
    let bestArea = canvas.width * Math.max(0, canvas.height - best.size);
    for (const band of bands) {
      const horizontal = band.side === "left" || band.side === "right";
      const area = horizontal
        ? Math.max(0, canvas.width - band.size) * canvas.height
        : canvas.width * Math.max(0, canvas.height - band.size);
      if (area > bestArea) {
        best = band;
        bestArea = area;
      }
    }
    insets = { ...insets, [best.side]: Math.max(insets[best.side], best.size) };
  }
  return insets;
}

/** The pan that puts `point` at the middle of the canvas minus `insets`, at `zoom`. */
export function centerPan(point: Point, zoom: number, width: number, height: number, insets: Insets): Point {
  const areaWidth = Math.max(1, width - insets.left - insets.right);
  const areaHeight = Math.max(1, height - insets.top - insets.bottom);
  return { x: insets.left + areaWidth / 2 - point.x * zoom, y: insets.top + areaHeight / 2 - point.y * zoom };
}

/**
 * The smallest pan, at the current zoom, that brings every box inside the canvas minus `insets`;
 * null when they all are already (within half a pixel). The boxes are in priority order (the
 * selected paper, then the centre, then their labels): per axis, a box that cannot fit together
 * with the ones before it is left out, and a box larger than the free area is centred in it.
 */
export function revealPan(
  boxes: readonly Box[],
  view: { zoom: number; pan: Point },
  width: number,
  height: number,
  insets: Insets,
): Point | null {
  const shiftFor = (low: number, high: number, spans: readonly [number, number][]): number => {
    let min = -Infinity;
    let max = Infinity;
    for (const [from, to] of spans) {
      // The shifts that put [from, to] inside [low, high]; a span wider than the area is centred.
      const fits = to - from <= high - low;
      const lo = fits ? low - from : (low + high) / 2 - (from + to) / 2;
      const hi = fits ? high - to : lo;
      const nextMin = Math.max(min, lo);
      const nextMax = Math.min(max, hi);
      if (nextMin > nextMax) continue;
      min = nextMin;
      max = nextMax;
    }
    if (min === -Infinity && max === Infinity) return 0;
    return Math.min(max, Math.max(min, 0));
  };
  const { zoom, pan } = view;
  const dx = shiftFor(
    insets.left,
    width - insets.right,
    boxes.map((box) => [box.x1 * zoom + pan.x, box.x2 * zoom + pan.x]),
  );
  const dy = shiftFor(
    insets.top,
    height - insets.bottom,
    boxes.map((box) => [box.y1 * zoom + pan.y, box.y2 * zoom + pan.y]),
  );
  if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) return null;
  return { x: pan.x + dx, y: pan.y + dy };
}

export interface FitOptions {
  /** Fitting never zooms past this (small graphs keep their designed size). */
  maxZoom: number;
  /** …nor under this; then the view is centred on `focus` where the points do not fit. */
  minZoom?: number;
  /** The point to keep in view when the fit is clamped (the ego centre); default the box centre. */
  focus?: Point | null;
  /** Model-space margin around the points (node radius, labels). */
  margin: number;
  /** Canvas pixels covered by floating controls, kept clear of the graph. */
  insets: Insets;
}

/** Labels never grow past this factor (a whole-library fit hides them instead). */
export const MAX_LABEL_SCALE = 3;

/**
 * Zoom: the fit of all `points` (plus `margin`) in the `width` × `height` canvas minus `insets`,
 * within [`minZoom`, `maxZoom`]. Pan: per axis, the points' box centred in that area when it fits,
 * else `focus` centred as far as the box allows (it still reaches both edges of the area).
 */
export function fitViewport(
  points: readonly Point[],
  width: number,
  height: number,
  { maxZoom, minZoom = 0, focus = null, margin, insets }: FitOptions,
): { zoom: number; pan: Point } {
  const areaWidth = Math.max(1, width - insets.left - insets.right);
  const areaHeight = Math.max(1, height - insets.top - insets.bottom);
  if (points.length === 0) return { zoom: 1, pan: { x: insets.left + areaWidth / 2, y: insets.top + areaHeight / 2 } };
  let x1 = Infinity;
  let x2 = -Infinity;
  let y1 = Infinity;
  let y2 = -Infinity;
  for (const point of points) {
    x1 = Math.min(x1, point.x);
    x2 = Math.max(x2, point.x);
    y1 = Math.min(y1, point.y);
    y2 = Math.max(y2, point.y);
  }
  const boxWidth = x2 - x1 + 2 * margin;
  const boxHeight = y2 - y1 + 2 * margin;
  const zoom = Math.max(minZoom, Math.min(maxZoom, areaWidth / boxWidth, areaHeight / boxHeight));
  // Per axis: the box centred when it fits; else the focus centred, moved just enough that the
  // box still reaches both edges of the area (no empty band beside a long timeline).
  const centerOn = (low: number, high: number, area: number, at: number | undefined): number => {
    const middle = (low + high) / 2;
    const half = area / 2 / zoom;
    if (at === undefined || high - low + 2 * margin <= 2 * half + 0.5 / zoom) return middle;
    return Math.min(high + margin - half, Math.max(low - margin + half, at));
  };
  const centerX = centerOn(x1, x2, areaWidth, focus?.x);
  const centerY = centerOn(y1, y2, areaHeight, focus?.y);
  return {
    zoom,
    pan: { x: insets.left + areaWidth / 2 - centerX * zoom, y: insets.top + areaHeight / 2 - centerY * zoom },
  };
}

/** How much larger than designed labels are drawn (model units) at `zoom`, so they read at least
 * at their designed size on screen; rounded to 0.05 so a near-identical fit does not restyle. */
export function labelScaleFor(zoom: number, max = MAX_LABEL_SCALE): number {
  if (!(zoom > 0)) return 1;
  const scale = Math.min(max, Math.max(1, 1 / zoom));
  return Math.ceil(scale * 20) / 20;
}
