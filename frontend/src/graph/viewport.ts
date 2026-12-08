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
