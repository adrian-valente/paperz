/**
 * The reader's layout: from 1100 px of viewer width the page shares the row with the margin
 * column (A6); below, the page takes the full width (16 px each side) — never squeezed by a
 * side panel.
 */

import {
  MARGIN_GAP,
  MAX_FIT_PAGE_WIDTH,
  MARGIN_MIN_WIDTH,
  NOTE_CARD_WIDTH,
  readerGeometry,
} from "@/components/reader/reader-geometry";

const LETTER = [{ width: 612, height: 792 }];

describe("readerGeometry", () => {
  it("uses the full width below 1100 px (760 px window: no side panel)", () => {
    const geometry = readerGeometry(760, LETTER);
    expect(geometry.wide).toBe(false);
    expect(geometry.marginWidth).toBe(0);
    expect(geometry.fit * 612).toBeCloseTo(760 - 32, 5);
  });

  it("reserves the margin column from 1100 px", () => {
    const geometry = readerGeometry(MARGIN_MIN_WIDTH, LETTER);
    // 1100 − 64 − 268 = 768 px: below the cap, so the page fills its column.
    expect(geometry.wide).toBe(true);
    expect(geometry.marginWidth).toBe(MARGIN_GAP + NOTE_CARD_WIDTH);
    expect(geometry.fit * 612).toBeCloseTo(MARGIN_MIN_WIDTH - 64 - MARGIN_GAP - NOTE_CARD_WIDTH, 5);
  });

  it("keeps the page at a readable size on a large window", () => {
    expect(readerGeometry(2400, LETTER).fit * 612).toBeCloseTo(MAX_FIT_PAGE_WIDTH, 5);
    expect(readerGeometry(900, LETTER).fit * 612).toBeCloseTo(900 - 32, 5);
  });

  it("has no margin when the reader shows no annotations", () => {
    expect(readerGeometry(1400, LETTER, { withMargin: false }).wide).toBe(false);
  });
});
