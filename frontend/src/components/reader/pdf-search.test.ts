/**
 * Search in the PDF: the page text read from pdf.js text items, matched like the deep-link
 * passages (case, whitespace and hyphenation normalized), every hit with its page, its
 * occurrence on the page (for the flash), its context and its height on the page.
 */

import { buildPageText, searchPages } from "@/components/reader/pdf-search";
import { findPassage } from "@/components/reader/passage";

const item = (str: string, baseline: number, height = 10) => ({ str, transform: [1, 0, 0, 1, 72, baseline], height });

describe("buildPageText", () => {
  it("joins the text items like the text layer reads them and skips marked content", () => {
    const text = buildPageText([item("Deep bidirec-", 700), { type: "beginMarkedContent" }, item("tional models", 686)], 792);
    expect(text.raw).toBe("Deep bidirec-\ntional models");
    expect(text.normalized.text).toBe("deep bidirectional models");
    expect(text.hasText).toBe(true);
    expect(text.itemTops[0]).toBeCloseTo(1 - 710 / 792, 5);
  });

  it("knows a page without text (a scan)", () => {
    expect(buildPageText([], 792).hasText).toBe(false);
    expect(buildPageText([item("   ", 700)], 792).hasText).toBe(false);
  });
});

describe("searchPages", () => {
  const pages = [
    buildPageText([item("The model is a shell.", 700), item("A meter and a Shell", 686)], 792),
    undefined,
    buildPageText([item("No match here", 700)], 792),
    buildPageText([item("one more shell", 300)], 792),
  ];

  it("finds every hit in reading order, case-insensitively, with its occurrence on the page", () => {
    const { hits, truncated } = searchPages(pages, "shell");
    expect(truncated).toBe(false);
    expect(hits.map((hit) => [hit.page, hit.occurrence])).toEqual([
      [1, 0],
      [1, 1],
      [4, 0],
    ]);
    expect(hits[1]!.match).toBe("Shell");
    expect(hits[0]!.before).toBe("The model is a ");
    expect(hits[0]!.after.startsWith(". A meter")).toBe(true);
    expect(hits[2]!.top).toBeCloseTo(1 - 310 / 792, 5);
  });

  it("caps the hits and says so", () => {
    const { hits, truncated } = searchPages(pages, "shell", 2);
    expect(hits).toHaveLength(2);
    expect(truncated).toBe(true);
  });

  it("returns nothing for a blank query", () => {
    expect(searchPages(pages, "   ").hits).toEqual([]);
  });

  it("agrees with the flash on which match is the n-th one", () => {
    const page = pages[0]!;
    const second = findPassage(page.raw, "shell", 1);
    expect(second).not.toBeNull();
    expect(page.normalized.text.slice(second!.start, second!.end)).toBe("shell");
    expect(second!.start).toBeGreaterThan(findPassage(page.raw, "shell", 0)!.start);
    expect(findPassage(page.raw, "shell", 2)).toBeNull();
  });
});
