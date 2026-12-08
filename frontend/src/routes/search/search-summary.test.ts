/**
 * The search page's one-line summary (slide 07) and the recent queries kept per browser.
 */

import { describe, expect, it } from "vitest";

import { RECENT_QUERIES_MAX, readRecentQueries, rememberQuery } from "@/components/search/search-recent";
import { hasRefinements, refineSummary, resultCountText, yearRangeText } from "@/routes/search/search-summary";

describe("refineSummary", () => {
  it("says the mode, the scope and the years by default", () => {
    expect(refineSummary({ q: "x" })).toEqual(["Hybrid", "library", "any year"]);
    expect(refineSummary({ q: "x", mode: "semantic", scope: "all", yearFrom: 2016, yearTo: 2020 })).toEqual([
      "Meaning",
      "library and references",
      "2016–2020",
    ]);
  });

  it("adds the active filters with their names when known", () => {
    expect(
      refineSummary(
        { q: "x", type: "method", label: "l1", pool: "p1", status: "needs_pdf", citationType: "builds_on" },
        { type: "Method", label: "Transformers", citationType: "Builds on" },
      ),
    ).toEqual(["Hybrid", "library", "any year", "Method", "Transformers", "Needs PDF", "cited as Builds on"]);
    expect(refineSummary({ q: "x", pool: "p1" }, { pool: "Topics" })).toContain("any label in Topics");
  });

  it("formats years and counts", () => {
    expect(yearRangeText()).toBe("any year");
    expect(yearRangeText(2016)).toBe("from 2016");
    expect(yearRangeText(undefined, 2020)).toBe("until 2020");
    expect(yearRangeText(2020, 2020)).toBe("2020");
    expect(resultCountText(1)).toBe("1 result");
    expect(resultCountText(0)).toBe("0 results");
  });

  it("knows whether anything is refined", () => {
    expect(hasRefinements({ q: "x" })).toBe(false);
    expect(hasRefinements({ q: "x", mode: "hybrid", scope: "library" })).toBe(false);
    expect(hasRefinements({ q: "x", cites: "p" })).toBe(true);
    expect(hasRefinements({ q: "x", yearTo: 2000 })).toBe(true);
  });
});

describe("recent queries", () => {
  function memoryStorage(): Pick<Storage, "getItem" | "setItem"> {
    const values = new Map<string, string>();
    return { getItem: (key) => values.get(key) ?? null, setItem: (key, value) => void values.set(key, value) };
  }

  it("keeps the latest first, without case-insensitive duplicates, capped", () => {
    const storage = memoryStorage();
    rememberQuery("attention", storage);
    rememberQuery("diffusion", storage);
    expect(rememberQuery("Attention", storage)).toEqual(["Attention", "diffusion"]);
    for (let i = 0; i < RECENT_QUERIES_MAX + 2; i += 1) rememberQuery(`q${i}`, storage);
    expect(readRecentQueries(storage)).toHaveLength(RECENT_QUERIES_MAX);
    expect(rememberQuery("   ", storage)[0]).toBe(`q${RECENT_QUERIES_MAX + 1}`);
  });

  it("survives broken or missing storage", () => {
    expect(readRecentQueries(null)).toEqual([]);
    expect(readRecentQueries({ getItem: () => "{not json", setItem: () => {} })).toEqual([]);
    expect(
      rememberQuery("x", {
        getItem: () => null,
        setItem: () => {
          throw new Error("quota");
        },
      }),
    ).toEqual(["x"]);
  });
});
