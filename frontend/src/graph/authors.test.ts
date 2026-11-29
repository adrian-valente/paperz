/**
 * Unit tests for the compact author line of the graph side panel (`src/graph/authors.ts`):
 * 0, 1, 3 and 5 authors (first 3 names, then "et al." with the total count).
 */

import { describe, expect, it } from "vitest";

import { AUTHORS_SHORT_MAX, formatAuthorsShort } from "@/graph/authors";

const names = (list: string[]) => list.map((name) => ({ name }));

describe("formatAuthorsShort", () => {
  it("returns null for no authors", () => {
    expect(formatAuthorsShort([])).toBeNull();
  });

  it("returns the single author for one author", () => {
    expect(formatAuthorsShort(names(["Ada Lovelace"]))).toBe("Ada Lovelace");
  });

  it("joins up to 3 authors without et al.", () => {
    expect(formatAuthorsShort(names(["Ada Lovelace", "Bob Ross"]))).toBe("Ada Lovelace, Bob Ross");
    expect(formatAuthorsShort(names(["Ada Lovelace", "Bob Ross", "Carol Danvers"]))).toBe(
      "Ada Lovelace, Bob Ross, Carol Danvers",
    );
  });

  it("shows the first 3 authors then et al. with the total for more than 3", () => {
    expect(AUTHORS_SHORT_MAX).toBe(3);
    expect(formatAuthorsShort(names(["A", "B", "C", "D"]))).toBe("A, B, C et al. (4)");
    expect(formatAuthorsShort(names(["A", "B", "C", "D", "E"]))).toBe("A, B, C et al. (5)");
  });
});
