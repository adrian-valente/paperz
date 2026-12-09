/**
 * Unit tests for the selection → normalized-rects conversion (`rects.ts`): the
 * conversion must be correct at any zoom (inputs are CSS px of the zoomed page), clip to the
 * page box, drop empty rects, merge same-line rects (but not across a two-column gutter), keep
 * reading order and cap at `MAX_RECTS`.
 */
import { describe, expect, it } from "vitest";

import {
  clientRectsToNormalized,
  firstRectY0,
  MAX_RECTS,
  rectToPixels,
  type ClientRectLike,
  type PageRectLike,
} from "@/components/annotations/rects";

// A US-letter page at scale 1, placed at (100, 50) in the viewport.
const PAGE_W = 612;
const PAGE_H = 792;
const PAGE_LEFT = 100;
const PAGE_TOP = 50;

/** The page rect as the viewer reports it at `scale` (CSS px of the zoomed page). */
function pageAt(scale: number): PageRectLike {
  return { left: PAGE_LEFT, top: PAGE_TOP, width: PAGE_W * scale, height: PAGE_H * scale };
}

/** A client rect for the normalized rect `r` on a page rendered at `scale`. */
function clientRectAt(scale: number, r: { x0: number; y0: number; x1: number; y1: number }): ClientRectLike {
  return {
    left: PAGE_LEFT + r.x0 * PAGE_W * scale,
    top: PAGE_TOP + r.y0 * PAGE_H * scale,
    right: PAGE_LEFT + r.x1 * PAGE_W * scale,
    bottom: PAGE_TOP + r.y1 * PAGE_H * scale,
  };
}

const close = (actual: number, expected: number) => expect(actual).toBeCloseTo(expected, 6);

describe("clientRectsToNormalized", () => {
  it.each([0.5, 1, 2.5])("is zoom-independent at scale %s", (scale) => {
    const page = pageAt(scale);
    const [rect] = clientRectsToNormalized(
      [clientRectAt(scale, { x0: 0.1, y0: 0.2, x1: 0.5, y1: 0.25 })],
      page,
    );
    expect(rect).toBeDefined();
    close(rect!.x0, 0.1);
    close(rect!.y0, 0.2);
    close(rect!.x1, 0.5);
    close(rect!.y1, 0.25);
  });

  it("normalizes relative to the page's own position in the viewport", () => {
    // Same rendered rect, but the page sits elsewhere in the viewport (scrolled horizontally).
    const page = { left: 700, top: -300, width: PAGE_W, height: PAGE_H };
    const [rect] = clientRectsToNormalized(
      [{ left: 700 + 61.2, top: -300 + 158.4, right: 700 + 306, bottom: -300 + 198 }],
      page,
    );
    expect(rect).toBeDefined();
    close(rect!.x0, 0.1);
    close(rect!.y0, 0.2);
    close(rect!.x1, 0.5);
    close(rect!.y1, 0.25);
  });

  it("keeps one rect per line and restores reading order for a multi-line selection", () => {
    const page = pageAt(1);
    // Given bottom-up (as some selection geometries produce), still read top-to-bottom.
    const rects = clientRectsToNormalized(
      [
        clientRectAt(1, { x0: 0.2, y0: 0.5, x1: 0.6, y1: 0.52 }),
        clientRectAt(1, { x0: 0.1, y0: 0.2, x1: 0.7, y1: 0.22 }),
      ],
      page,
    );
    expect(rects).toHaveLength(2);
    close(rects[0]!.y0, 0.2);
    close(rects[1]!.y0, 0.5);
  });

  it("merges same-line rects separated by a word space into one rect per line", () => {
    const page = pageAt(1);
    const rects = clientRectsToNormalized(
      [
        clientRectAt(1, { x0: 0.1, y0: 0.3, x1: 0.3, y1: 0.32 }),
        clientRectAt(1, { x0: 0.31, y0: 0.3, x1: 0.5, y1: 0.32 }), // gap 0.01 < 0.02
      ],
      page,
    );
    expect(rects).toHaveLength(1);
    close(rects[0]!.x0, 0.1);
    close(rects[0]!.x1, 0.5);
    close(rects[0]!.y0, 0.3);
    close(rects[0]!.y1, 0.32);
  });

  it("merges a chain of word gaps on one line into a single rect", () => {
    const page = pageAt(1);
    const rects = clientRectsToNormalized(
      [
        clientRectAt(1, { x0: 0.1, y0: 0.3, x1: 0.2, y1: 0.32 }),
        clientRectAt(1, { x0: 0.215, y0: 0.3, x1: 0.3, y1: 0.32 }),
        clientRectAt(1, { x0: 0.315, y0: 0.3, x1: 0.45, y1: 0.32 }),
      ],
      page,
    );
    expect(rects).toHaveLength(1);
    close(rects[0]!.x0, 0.1);
    close(rects[0]!.x1, 0.45);
  });

  it("merges rects whose vertical extents overlap enough, even with different heights", () => {
    const page = pageAt(1);
    const rects = clientRectsToNormalized(
      [
        clientRectAt(1, { x0: 0.1, y0: 0.3, x1: 0.2, y1: 0.32 }), // h 0.02
        clientRectAt(1, { x0: 0.205, y0: 0.308, x1: 0.4, y1: 0.35 }), // overlap 0.012/0.02 = 0.6
      ],
      page,
    );
    expect(rects).toHaveLength(1);
  });

  it("does not merge rects on different lines (small vertical overlap)", () => {
    const page = pageAt(1);
    const rects = clientRectsToNormalized(
      [
        clientRectAt(1, { x0: 0.1, y0: 0.3, x1: 0.4, y1: 0.32 }),
        clientRectAt(1, { x0: 0.1, y0: 0.315, x1: 0.4, y1: 0.36 }), // overlap 0.005/0.02 = 0.25
      ],
      page,
    );
    expect(rects).toHaveLength(2);
  });

  it("keeps a selection across a two-column gutter as separate rects", () => {
    const page = pageAt(1);
    // Left column ends at 0.45, right column starts at 0.55: gutter 0.1 >> word space.
    const rects = clientRectsToNormalized(
      [
        clientRectAt(1, { x0: 0.08, y0: 0.3, x1: 0.45, y1: 0.32 }),
        clientRectAt(1, { x0: 0.55, y0: 0.3, x1: 0.92, y1: 0.32 }),
      ],
      page,
    );
    expect(rects).toHaveLength(2);
    close(rects[0]!.x1, 0.45);
    close(rects[1]!.x0, 0.55);
  });

  it("clips rects reaching past the page edges to [0, 1]", () => {
    const page = pageAt(2);
    const [rect] = clientRectsToNormalized(
      [
        {
          left: PAGE_LEFT - 50, // 50 px left of the page
          top: PAGE_TOP - 20, // above the page
          right: PAGE_LEFT + PAGE_W * 2 + 80, // past the right edge
          bottom: PAGE_TOP + PAGE_H * 2 + 10, // below the bottom
        },
      ],
      page,
    );
    expect(rect).toEqual({ x0: 0, y0: 0, x1: 1, y1: 1 });
  });

  it("drops rects fully outside the page and zero-area rects", () => {
    const page = pageAt(1);
    const rects = clientRectsToNormalized(
      [
        { left: PAGE_LEFT + PAGE_W + 10, top: PAGE_TOP, right: PAGE_LEFT + PAGE_W + 60, bottom: PAGE_TOP + 20 }, // right of page
        { left: PAGE_LEFT, top: PAGE_TOP - 30, right: PAGE_LEFT + 100, bottom: PAGE_TOP - 10 }, // above page
        { left: PAGE_LEFT + 10, top: PAGE_TOP + 10, right: PAGE_LEFT + 10, bottom: PAGE_TOP + 30 }, // zero width
        { left: PAGE_LEFT + 10, top: PAGE_TOP + 10, right: PAGE_LEFT + 60, bottom: PAGE_TOP + 10 }, // zero height
        clientRectAt(1, { x0: 0.1, y0: 0.1, x1: 0.2, y1: 0.12 }),
      ],
      page,
    );
    expect(rects).toHaveLength(1);
    close(rects[0]!.x0, 0.1);
  });

  it("caps the result at MAX_RECTS, keeping the first rects in reading order", () => {
    const page = pageAt(1);
    const many: ClientRectLike[] = [];
    for (let i = 0; i < MAX_RECTS + 50; i += 1) {
      many.push(clientRectAt(1, { x0: 0.1, y0: i / (MAX_RECTS + 60), x1: 0.8, y1: i / (MAX_RECTS + 60) + 0.001 }));
    }
    const rects = clientRectsToNormalized(many, page);
    expect(rects).toHaveLength(MAX_RECTS);
    // The kept rects are the topmost ones.
    close(rects[0]!.y0, 0);
    close(rects.at(-1)!.y0, (MAX_RECTS - 1) / (MAX_RECTS + 60));
  });

  it("returns [] for a degenerate page rect", () => {
    expect(clientRectsToNormalized([{ left: 0, top: 0, right: 10, bottom: 10 }], { left: 0, top: 0, width: 0, height: 0 })).toEqual([]);
  });
});

/**
 * NaN coordinates must never reach the API: the contract's `NormalizedRect`
 * (`backend/paperz/contracts/annotations.py`) has `ge=0.0, le=1.0` bounds and pydantic rejects
 * NaN, so a NaN rect would 422 the create and the optimistic row would roll back — the user's
 * highlight would silently fail.
 */
describe("clientRectsToNormalized: NaN / degenerate inputs", () => {
  const page = pageAt(1);

  function allFinite(rects: { x0: number; y0: number; x1: number; y1: number }[]): boolean {
    return rects.every(
      (r) => Number.isFinite(r.x0) && Number.isFinite(r.y0) && Number.isFinite(r.x1) && Number.isFinite(r.y1),
    );
  }

  it("drops client rects with NaN coordinates instead of emitting NaN rects", () => {
    const rects = clientRectsToNormalized(
      [
        { left: NaN, top: NaN, right: NaN, bottom: NaN },
        { left: 100, top: 50, right: 200, bottom: 70 }, // a valid rect on the page
      ],
      page,
    );
    expect(rects).toHaveLength(1);
    expect(allFinite(rects)).toBe(true);
    expect(rects[0]).toEqual({ x0: 0, y0: 0, x1: expect.any(Number), y1: expect.any(Number) });
    expect(rects[0]!.x1).toBeCloseTo(100 / 612, 6);
  });

  it("returns [] for a page rect with NaN width/height", () => {
    const rects = clientRectsToNormalized(
      [{ left: 0, top: 0, right: 10, bottom: 10 }],
      { left: 0, top: 0, width: NaN, height: NaN },
    );
    expect(rects).toEqual([]);
  });

  it("returns [] for a page rect with a negative size", () => {
    expect(
      clientRectsToNormalized([{ left: 0, top: 0, right: 10, bottom: 10 }], { left: 0, top: 0, width: -612, height: 792 }),
    ).toEqual([]);
  });

  it("clamps infinite client coordinates to the page box", () => {
    const [rect] = clientRectsToNormalized([{ left: -Infinity, top: -Infinity, right: Infinity, bottom: Infinity }], page);
    expect(rect).toEqual({ x0: 0, y0: 0, x1: 1, y1: 1 });
  });
});

describe("rectToPixels / firstRectY0", () => {
  it("converts a normalized rect to overlay pixels at the rendered page size", () => {
    const px = rectToPixels({ x0: 0.25, y0: 0.5, x1: 0.75, y1: 0.6 }, { width: 800, height: 1000 });
    close(px.left, 200);
    close(px.top, 500);
    close(px.width, 400);
    close(px.height, 100);
  });

  it("firstRectY0 is the smallest y0 (0 for no rects)", () => {
    expect(firstRectY0([])).toBe(0);
    expect(firstRectY0([{ x0: 0, y0: 0.4, x1: 1, y1: 0.5 }, { x0: 0, y0: 0.2, x1: 1, y1: 0.3 }])).toBeCloseTo(0.2);
  });
});
