/**
 * Zoom / scroll geometry of the reader (planning T43): layout computation, fit-width scale, page
 * lookup, zoom factor clamping and the zoom anchoring math (the page at the top of the viewport
 * keeps its relative offset, clamped to the scrollable range).
 */

import {
  clampZoom,
  computePageLayout,
  fitScale,
  pageIndexAt,
  ZOOM_MAX,
  ZOOM_MIN,
  ZOOM_STEP,
  zoomAnchoredScrollTop,
  zoomIn,
  zoomOut,
} from "@/components/reader/zoom";

const SIZES = [
  { width: 612, height: 792 },
  { width: 612, height: 792 },
  { width: 612, height: 1000 },
];

describe("computePageLayout / fitScale", () => {
  it("stacks pages with the gap, scaling sizes", () => {
    const layout = computePageLayout(SIZES, 2, 10);
    expect(layout.entries).toEqual([
      { top: 0, width: 1224, height: 1584 },
      { top: 1594, width: 1224, height: 1584 },
      { top: 3188, width: 1224, height: 2000 },
    ]);
    expect(layout.totalHeight).toBe(3188 + 2000 + 10);
  });

  it("computes the fit-width scale from the widest page", () => {
    expect(fitScale(800, SIZES)).toBeCloseTo(800 / 612);
    expect(fitScale(800, [{ width: 1000, height: 100 }, { width: 500, height: 100 }])).toBeCloseTo(0.8);
    expect(fitScale(0, SIZES)).toBe(1);
  });
});

describe("pageIndexAt", () => {
  const layout = computePageLayout(SIZES, 1, 16);

  it("returns the page containing the scroll position", () => {
    expect(pageIndexAt(0, layout.entries)).toBe(0);
    expect(pageIndexAt(layout.entries.at(1)!.top, layout.entries)).toBe(1);
    expect(pageIndexAt(layout.entries.at(1)!.top + 5, layout.entries)).toBe(1);
    expect(pageIndexAt(99999, layout.entries)).toBe(2);
    expect(pageIndexAt(10, [])).toBe(-1);
  });
});

describe("zoom factors", () => {
  it("steps in/out and clamps", () => {
    expect(zoomIn(1)).toBeCloseTo(ZOOM_STEP);
    expect(zoomOut(1)).toBeCloseTo(1 / ZOOM_STEP);
    expect(clampZoom(1000)).toBe(ZOOM_MAX);
    expect(clampZoom(0.01)).toBe(ZOOM_MIN);
    expect(zoomIn(ZOOM_MAX)).toBe(ZOOM_MAX);
    expect(zoomOut(ZOOM_MIN)).toBe(ZOOM_MIN);
  });
});

describe("zoomAnchoredScrollTop", () => {
  const layout = computePageLayout(SIZES, 1, 16);
  const viewportHeight = 600;

  it("keeps the page and the relative offset within it anchored", () => {
    // scrolled 100px into page 2 (top = 808)
    const scrollTop = layout.entries.at(1)!.top + 100;
    const factor = 1.25;
    const next = zoomAnchoredScrollTop(scrollTop, layout.entries, layout.totalHeight, factor, viewportHeight);
    const fraction = 100 / layout.entries.at(1)!.height;
    expect(next).toBeCloseTo(layout.entries.at(1)!.top * factor + fraction * layout.entries.at(1)!.height * factor);
    // the anchored point is still inside page 2 after zooming
    expect(pageIndexAt(next, layout.entries.map((e) => ({ ...e, top: e.top * factor, height: e.height * factor })))).toBe(1);
  });

  it("scales linearly when the gap scales too (scrollTop * factor)", () => {
    const scrollTop = 500;
    const next = zoomAnchoredScrollTop(scrollTop, layout.entries, layout.totalHeight, 2, viewportHeight);
    expect(next).toBeCloseTo(1000);
  });

  it("clamps at the end of the document", () => {
    const scrollTop = layout.totalHeight; // past the end
    const next = zoomAnchoredScrollTop(scrollTop, layout.entries, layout.totalHeight, 5, viewportHeight);
    expect(next).toBe(layout.totalHeight * 5 - viewportHeight);
  });

  it("clamps at the top", () => {
    expect(zoomAnchoredScrollTop(0, layout.entries, layout.totalHeight, 2, viewportHeight)).toBe(0);
  });

  it("returns 0 without pages", () => {
    expect(zoomAnchoredScrollTop(100, [], 0, 2, viewportHeight)).toBe(0);
  });
});
