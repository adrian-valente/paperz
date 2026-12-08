/**
 * The list a paper page was opened from (J / K): recorded per tab in `sessionStorage`, validated
 * on read, stepped through by `adjacentPaperId`.
 */
import {
  adjacentPaperId,
  MAX_PAPER_LIST_IDS,
  PAPER_LIST_STORAGE_KEY,
  readPaperListContext,
  rememberPaperList,
} from "@/components/papers/paper-list-context";

beforeEach(() => {
  window.sessionStorage.clear();
});

describe("paper list context", () => {
  it("round-trips through sessionStorage", () => {
    rememberPaperList({ ids: ["a", "b", "c"], label: "Seeds", href: "/library?seed=seed" });
    expect(readPaperListContext()).toEqual({ ids: ["a", "b", "c"], label: "Seeds", href: "/library?seed=seed" });
  });

  it("keeps at most MAX_PAPER_LIST_IDS ids", () => {
    const ids = Array.from({ length: MAX_PAPER_LIST_IDS + 5 }, (_, index) => `p${index}`);
    rememberPaperList({ ids, label: "All papers", href: "/library" });
    expect(readPaperListContext()?.ids).toHaveLength(MAX_PAPER_LIST_IDS);
  });

  it("ignores malformed or foreign entries", () => {
    window.sessionStorage.setItem(PAPER_LIST_STORAGE_KEY, "{not json");
    expect(readPaperListContext()).toBeNull();
    window.sessionStorage.setItem(PAPER_LIST_STORAGE_KEY, JSON.stringify({ ids: [1, 2], label: "x", href: "/x" }));
    expect(readPaperListContext()).toBeNull();
    window.sessionStorage.setItem(PAPER_LIST_STORAGE_KEY, JSON.stringify({ ids: ["a"], label: "x", href: "https://evil.example" }));
    expect(readPaperListContext()).toBeNull();
    window.sessionStorage.setItem(PAPER_LIST_STORAGE_KEY, JSON.stringify({ ids: ["a"], label: "x", href: "//evil.example" }));
    expect(readPaperListContext()).toBeNull();
  });

  it("steps to the next and previous paper, and stops at the ends or outside the list", () => {
    const context = { ids: ["a", "b", "c"], label: "All papers", href: "/library" };
    expect(adjacentPaperId(context, "b", 1)).toBe("c");
    expect(adjacentPaperId(context, "b", -1)).toBe("a");
    expect(adjacentPaperId(context, "c", 1)).toBeNull();
    expect(adjacentPaperId(context, "a", -1)).toBeNull();
    expect(adjacentPaperId(context, "z", 1)).toBeNull();
    expect(adjacentPaperId(null, "a", 1)).toBeNull();
  });
});
