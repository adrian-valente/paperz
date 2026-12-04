/**
 * Adversarial review tests for T47 `rects.ts` — degenerate inputs (planning T47 explicitly
 * requires handling "zero-size page rects or NaN"). NaN coordinates must never reach the API:
 * `NormalizedRect` in the frozen contract (`backend/paperz/contracts/annotations.py`) has
 * `ge=0.0, le=1.0` bounds, and pydantic rejects NaN, so a NaN rect would 422 the create and the
 * optimistic row would roll back — the user's highlight silently fails.
 */
import { describe, expect, it } from "vitest";

import { clientRectsToNormalized } from "@/components/annotations/rects";

const PAGE = { left: 100, top: 50, width: 612, height: 792 };

function allFinite(rects: { x0: number; y0: number; x1: number; y1: number }[]): boolean {
  return rects.every(
    (r) => Number.isFinite(r.x0) && Number.isFinite(r.y0) && Number.isFinite(r.x1) && Number.isFinite(r.y1),
  );
}

describe("T47 review: NaN / degenerate inputs", () => {
  it("drops client rects with NaN coordinates instead of emitting NaN rects", () => {
    const rects = clientRectsToNormalized(
      [
        { left: NaN, top: NaN, right: NaN, bottom: NaN },
        { left: 100, top: 50, right: 200, bottom: 70 }, // a valid rect on the page
      ],
      PAGE,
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
    const [rect] = clientRectsToNormalized([{ left: -Infinity, top: -Infinity, right: Infinity, bottom: Infinity }], PAGE);
    expect(rect).toEqual({ x0: 0, y0: 0, x1: 1, y1: 1 });
  });

  it("still returns [] for a zero-size page rect (regression)", () => {
    expect(clientRectsToNormalized([{ left: 0, top: 0, right: 10, bottom: 10 }], { left: 0, top: 0, width: 0, height: 0 })).toEqual([]);
  });
});
