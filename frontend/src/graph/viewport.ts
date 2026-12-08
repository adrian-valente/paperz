/**
 * The opening viewport of the by-year lane layout in ego scope, computed from the planned
 * positions so the layout animation and the viewport move together (one animation instead of a
 * fit followed by a pan to the centre). Pure, so vitest checks it without a canvas.
 */

export interface Point {
  x: number;
  y: number;
}

export interface ViewportBounds {
  /** Fitting never zooms past this (small graphs keep their designed size). */
  maxFitZoom: number;
  /** …nor below this around the centre (the wide year range stays readable). */
  minZoom: number;
  /** Model-space margin around the points (node radius + padding). */
  margin: number;
}

/**
 * Zoom: the fit of all `points` in a `width` × `height` canvas, clamped to
 * [`minZoom`, `maxFitZoom`]. Pan: `center` in the middle of the canvas.
 */
export function egoViewport(
  points: readonly Point[],
  center: Point,
  width: number,
  height: number,
  bounds: ViewportBounds,
): { zoom: number; pan: Point } {
  let x1 = center.x;
  let x2 = center.x;
  let y1 = center.y;
  let y2 = center.y;
  for (const point of points) {
    x1 = Math.min(x1, point.x);
    x2 = Math.max(x2, point.x);
    y1 = Math.min(y1, point.y);
    y2 = Math.max(y2, point.y);
  }
  const boxWidth = x2 - x1 + 2 * bounds.margin;
  const boxHeight = y2 - y1 + 2 * bounds.margin;
  const fit = Math.min(width / boxWidth, height / boxHeight);
  const zoom = Math.max(bounds.minZoom, Math.min(bounds.maxFitZoom, fit));
  return { zoom, pan: { x: width / 2 - center.x * zoom, y: height / 2 - center.y * zoom } };
}
