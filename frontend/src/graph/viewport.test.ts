/**
 * The viewport padding around what floats over the graph canvas: the control capsule, the
 * selected paper's sheet (floating at the right, or docked to the bottom under 900 px). Fits and
 * centring use the canvas minus those bands, so the centre and the selected paper stay visible.
 */

import { describe, expect, it } from "vitest";

import {
  centerPan,
  coveredInsets,
  fitViewport,
  mergeInsets,
  NO_INSETS,
  revealPan,
  type Box,
  type Insets,
  type Point,
  type Rect,
} from "@/graph/viewport";

/** The by-year fit's own room (capsule, zoom stack, last column's labels), as in the adapter. */
const FIT_INSETS: Insets = { top: 72, right: 96, bottom: 48, left: 72 };
const GAP = 12;

/** 1440 × 900 window, sidebar expanded: the canvas right of the 232 px sidebar. */
const WIDE_CANVAS: Rect = { left: 232, top: 0, width: 1208, height: 900 };
/** The floating sheet: 380 px wide, 12 px from the top and right edges of the window. */
const RIGHT_SHEET: Rect = { left: 1440 - 12 - 380, top: 12, width: 380, height: 620 };
/** The control capsule: 16 px into the canvas, one row. */
const CAPSULE: Rect = { left: 248, top: 16, width: 700, height: 44 };

/** 760 × 900 window: the canvas under the 52 px top bar, above the 28 px attribution line. */
const NARROW_CANVAS: Rect = { left: 0, top: 52, width: 760, height: 820 };
/** The bottom sheet: 12 px from the sides, its top at 355. */
const BOTTOM_SHEET: Rect = { left: 12, top: 355, width: 736, height: 505 };
const NARROW_CAPSULE: Rect = { left: 16, top: 68, width: 700, height: 44 };

function rendered(point: Point, view: { zoom: number; pan: Point }): Point {
  return { x: point.x * view.zoom + view.pan.x, y: point.y * view.zoom + view.pan.y };
}

function insideFreeArea(point: Point, width: number, height: number, insets: Insets): boolean {
  return (
    point.x >= insets.left - 0.01 &&
    point.x <= width - insets.right + 0.01 &&
    point.y >= insets.top - 0.01 &&
    point.y <= height - insets.bottom + 0.01
  );
}

/** A by-year timeline: one column per year, 120 model units apart, a few papers per column. */
const TIMELINE: Point[] = Array.from({ length: 27 }, (_, column) => [
  { x: column * 120, y: -40 },
  { x: column * 120, y: 0 },
  { x: column * 120, y: 60 * (column % 4) },
]).flat();
/** BERT, the centre, in the second-to-last column (2019 of 1993–2019). */
const CENTRE: Point = { x: 25 * 120, y: 0 };

describe("coveredInsets", () => {
  it("turns the floating sheet into a right band and the capsule into a top band", () => {
    const insets = coveredInsets(WIDE_CANVAS, [CAPSULE, RIGHT_SHEET], GAP);
    // The sheet's left edge is 1048, 816 px into the canvas: 392 px hidden, plus the gap.
    expect(insets).toEqual({ top: 16 + 44 + GAP, right: 1208 - 816 + GAP, bottom: 0, left: 0 });
  });

  it("turns the bottom sheet of the narrow window into a bottom band", () => {
    const insets = coveredInsets(NARROW_CANVAS, [NARROW_CAPSULE, BOTTOM_SHEET], GAP);
    expect(insets.bottom).toBe(52 + 820 - 355 + GAP);
    expect(insets.top).toBe(68 + 44 - 52 + GAP);
    expect(insets.left).toBe(0);
    expect(insets.right).toBe(0);
  });

  it("ignores what lies outside the canvas, and nothing covers nothing", () => {
    expect(coveredInsets(WIDE_CANVAS, [], GAP)).toEqual(NO_INSETS);
    // The sidebar's search popover, left of the canvas.
    expect(coveredInsets(WIDE_CANVAS, [{ left: 0, top: 0, width: 232, height: 300 }], GAP)).toEqual(NO_INSETS);
  });

  it("keeps the deepest band when two covers share an edge", () => {
    const tall = { ...RIGHT_SHEET, left: RIGHT_SHEET.left - 40 };
    expect(coveredInsets(WIDE_CANVAS, [RIGHT_SHEET, tall], 0).right).toBe(1208 - (816 - 40));
  });
});

describe("fitting beside the sheet", () => {
  it("fits the whole timeline left of the floating sheet, the centre included", () => {
    const insets = mergeInsets(FIT_INSETS, coveredInsets(WIDE_CANVAS, [CAPSULE, RIGHT_SHEET], GAP));
    const view = fitViewport(TIMELINE, WIDE_CANVAS.width, WIDE_CANVAS.height, {
      maxZoom: 1.25,
      margin: 32,
      insets,
    });
    for (const point of TIMELINE) {
      expect(insideFreeArea(rendered(point, view), WIDE_CANVAS.width, WIDE_CANVAS.height, insets)).toBe(true);
    }
    // Without the sheet's band, the same fit puts the centre under the sheet (the defect).
    const unpadded = fitViewport(TIMELINE, WIDE_CANVAS.width, WIDE_CANVAS.height, {
      maxZoom: 1.25,
      margin: 32,
      insets: FIT_INSETS,
    });
    expect(rendered(CENTRE, unpadded).x).toBeGreaterThan(WIDE_CANVAS.width - insets.right);
    expect(rendered(CENTRE, view).x).toBeLessThanOrEqual(WIDE_CANVAS.width - insets.right);
  });

  it("keeps the centre between the capsule and the bottom sheet when the timeline is clamped", () => {
    const insets = mergeInsets(FIT_INSETS, coveredInsets(NARROW_CANVAS, [NARROW_CAPSULE, BOTTOM_SHEET], GAP));
    const view = fitViewport(TIMELINE, NARROW_CANVAS.width, NARROW_CANVAS.height, {
      maxZoom: 1.25,
      minZoom: 44 / 120,
      focus: CENTRE,
      margin: 32,
      insets,
    });
    expect(insideFreeArea(rendered(CENTRE, view), NARROW_CANVAS.width, NARROW_CANVAS.height, insets)).toBe(true);
  });
});

describe("revealPan", () => {
  const around = (point: Point, margin = 16): Box => ({
    x1: point.x - margin,
    y1: point.y - margin,
    x2: point.x + margin,
    y2: point.y + margin,
  });

  it("pans the centre out from under a sheet that opened over it, by the least it takes", () => {
    const insets = coveredInsets(WIDE_CANVAS, [CAPSULE, RIGHT_SHEET], GAP);
    // The whole timeline was fitted before the sheet opened: the centre is under it.
    const view = fitViewport(TIMELINE, WIDE_CANVAS.width, WIDE_CANVAS.height, { maxZoom: 1.25, margin: 32, insets: FIT_INSETS });
    expect(rendered(CENTRE, view).x).toBeGreaterThan(WIDE_CANVAS.width - insets.right);
    const pan = revealPan([around(CENTRE)], view, WIDE_CANVAS.width, WIDE_CANVAS.height, insets);
    expect(pan).not.toBeNull();
    const after = rendered(CENTRE, { zoom: view.zoom, pan: pan! });
    // Its margin box ends exactly at the sheet's band: no further than needed.
    expect(after.x + 16 * view.zoom).toBeCloseTo(WIDE_CANVAS.width - insets.right, 5);
    expect(pan!.y).toBeCloseTo(view.pan.y, 5);
  });

  it("does nothing when the papers are already clear of the sheet", () => {
    const view = { zoom: 1, pan: { x: 100, y: 100 } };
    const insets = coveredInsets(WIDE_CANVAS, [CAPSULE, RIGHT_SHEET], GAP);
    expect(revealPan([around({ x: 50, y: 200 })], view, WIDE_CANVAS.width, WIDE_CANVAS.height, insets)).toBeNull();
    expect(revealPan([], view, WIDE_CANVAS.width, WIDE_CANVAS.height, insets)).toBeNull();
  });

  it("lifts the selected paper above the bottom sheet, the centre too when both fit", () => {
    const insets = coveredInsets(NARROW_CANVAS, [NARROW_CAPSULE, BOTTOM_SHEET], GAP);
    const view = { zoom: 1, pan: { x: 0, y: 0 } };
    const selected = { x: 300, y: 500 };
    const centre = { x: 400, y: 420 };
    const pan = revealPan([around(selected), around(centre)], view, NARROW_CANVAS.width, NARROW_CANVAS.height, insets)!;
    for (const point of [selected, centre]) {
      expect(insideFreeArea(rendered(point, { zoom: 1, pan }), NARROW_CANVAS.width, NARROW_CANVAS.height, insets)).toBe(true);
    }
  });

  it("keeps the first paper when the two cannot both fit, and centres one larger than the area", () => {
    const insets: Insets = { top: 0, right: 0, bottom: 0, left: 0 };
    const view = { zoom: 1, pan: { x: 0, y: 0 } };
    const selected = { x: 900, y: 50 };
    const farAway = { x: -900, y: 50 };
    const pan = revealPan([around(selected), around(farAway)], view, 400, 300, insets)!;
    expect(insideFreeArea(rendered(selected, { zoom: 1, pan }), 400, 300, insets)).toBe(true);
    const huge: Box = { x1: 0, y1: 0, x2: 1000, y2: 100 };
    const centred = revealPan([huge], view, 400, 300, insets)!;
    expect(centred.x).toBeCloseTo(200 - 500, 5);
  });
});

describe("centerPan", () => {
  it("centres a paper in the canvas minus the capsule and the sheet", () => {
    const insets = coveredInsets(WIDE_CANVAS, [CAPSULE, RIGHT_SHEET], GAP);
    const pan = centerPan(CENTRE, 0.5, WIDE_CANVAS.width, WIDE_CANVAS.height, insets);
    const at = rendered(CENTRE, { zoom: 0.5, pan });
    expect(at.x).toBeCloseTo((WIDE_CANVAS.width - insets.right) / 2, 5);
    expect(at.y).toBeCloseTo(insets.top + (WIDE_CANVAS.height - insets.top) / 2, 5);
  });
});
