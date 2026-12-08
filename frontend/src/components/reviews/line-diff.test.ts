/**
 * Tests for the scaled `reviewDiff`: common prefix/suffix stripping (the typical incremental
 * case never builds a big table), the exact LCS result on middles, and the capped fallback
 * (`simplified`) for oversized middles — a full-rebuild page must not freeze the tab.
 */
import { foldUnchanged, MAX_LCS_CELLS, reviewDiff } from "@/components/reviews/line-diff";

describe("reviewDiff", () => {
  it("empty vs empty is no lines", () => {
    expect(reviewDiff("", "")).toEqual({ lines: [], simplified: false });
  });

  it("identical texts are all 'same' (prefix stripping makes this O(n))", () => {
    const text = Array.from({ length: 5000 }, (_, i) => `line ${i}`).join("\n");
    const { lines, simplified } = reviewDiff(text, text);
    expect(simplified).toBe(false);
    expect(lines).toHaveLength(5000);
    expect(lines.every((l) => l.kind === "same")).toBe(true);
  });

  it("a middle edit: prefix/suffix stripped, only the tiny middle goes through the exact LCS", () => {
    const n = 4000;
    const before = Array.from({ length: n }, (_, i) => `line ${i}`).join("\n");
    const after = before.replace(`line ${n / 2}`, "MIDDLE EDIT");
    const t0 = Date.now();
    const { lines, simplified } = reviewDiff(before, after);
    const dt = Date.now() - t0;
    expect(simplified).toBe(false);
    expect(lines).toHaveLength(n + 1);
    expect(lines.filter((l) => l.kind === "same")).toHaveLength(n - 1);
    expect(lines.filter((l) => l.kind === "add").map((l) => l.text)).toEqual(["MIDDLE EDIT"]);
    expect(lines.filter((l) => l.kind === "remove").map((l) => l.text)).toEqual([`line ${n / 2}`]);
    // With prefix/suffix stripping the LCS table is 1x1 — instant.
    expect(dt).toBeLessThan(1000);
  });

  it("edits at both ends (no common prefix/suffix, 4000x4000 > cap): falls back, still correct and fast", () => {
    const n = 4000;
    const before = Array.from({ length: n }, (_, i) => `line ${i}`).join("\n");
    const after = before.replace("line 0", "TOP EDIT").replace(`line ${n - 1}`, "BOTTOM EDIT");
    const t0 = Date.now();
    const { lines, simplified } = reviewDiff(before, after);
    const dt = Date.now() - t0;
    expect(simplified).toBe(true);
    expect(lines).toHaveLength(n + 2);
    expect(lines.filter((l) => l.kind === "same")).toHaveLength(n - 2);
    expect(lines.filter((l) => l.kind === "add").map((l) => l.text).sort()).toEqual(["BOTTOM EDIT", "TOP EDIT"]);
    expect(lines.filter((l) => l.kind === "remove").map((l) => l.text).sort()).toEqual(["line 0", `line ${n - 1}`]);
    expect(dt).toBeLessThan(1000);
  });

  it("falls back to a simplified line-set diff above the cell cap (no giant table)", () => {
    // No common prefix/suffix, middles larger than MAX_LCS_CELLS cells.
    const side = Math.ceil(Math.sqrt(MAX_LCS_CELLS)) + 10;
    const before = Array.from({ length: side }, (_, i) => `a ${i}`).join("\n");
    const after = Array.from({ length: side }, (_, i) => `b ${i}`).join("\n");
    const t0 = Date.now();
    const { lines, simplified } = reviewDiff(before, after);
    const dt = Date.now() - t0;
    expect(simplified).toBe(true);
    expect(lines.filter((l) => l.kind === "remove")).toHaveLength(side);
    expect(lines.filter((l) => l.kind === "add")).toHaveLength(side);
    // Linear fallback: fast even for very large inputs.
    expect(dt).toBeLessThan(1000);
  });

  it("the fallback still matches common lines as 'same'", () => {
    const side = Math.ceil(Math.sqrt(MAX_LCS_CELLS)) + 10;
    const before = Array.from({ length: side }, (_, i) => (i % 2 === 0 ? `same ${i}` : `a ${i}`)).join("\n");
    const after = Array.from({ length: side }, (_, i) => (i % 2 === 0 ? `same ${i}` : `b ${i}`)).join("\n");
    const { lines, simplified } = reviewDiff(before, after);
    expect(simplified).toBe(true);
    expect(lines.filter((l) => l.kind === "same")).toHaveLength(Math.ceil(side / 2));
    expect(lines.filter((l) => l.kind === "remove")).toHaveLength(side - Math.ceil(side / 2));
    expect(lines.filter((l) => l.kind === "add")).toHaveLength(side - Math.ceil(side / 2));
  });

  it("one-sided diffs are pure adds / pure removes", () => {
    expect(reviewDiff("", "x\ny").lines).toEqual([
      { kind: "add", text: "x" },
      { kind: "add", text: "y" },
    ]);
    expect(reviewDiff("x\ny", "").lines).toEqual([
      { kind: "remove", text: "x" },
      { kind: "remove", text: "y" },
    ]);
  });
});

describe("foldUnchanged", () => {
  const same = (text: string) => ({ kind: "same" as const, text });
  it("keeps every line of identical texts (nothing to fold around)", () => {
    const lines = [same("a"), same("b"), same("c"), same("d"), same("e")];
    expect(foldUnchanged(lines).every((row) => row.kind === "line")).toBe(true);
  });

  it("keeps two lines of context around a change and folds the longer unchanged runs", () => {
    const lines = [
      ...Array.from({ length: 8 }, (_, i) => same(`top ${i}`)),
      { kind: "remove" as const, text: "old" },
      { kind: "add" as const, text: "new" },
      ...Array.from({ length: 3 }, (_, i) => same(`bottom ${i}`)),
    ];
    const rows = foldUnchanged(lines);
    expect(rows[0]).toEqual({ kind: "fold", start: 0, lines: lines.slice(0, 6) });
    expect(rows.slice(1).map((row) => (row.kind === "line" ? row.line.text : "fold"))).toEqual([
      "top 6",
      "top 7",
      "old",
      "new",
      "bottom 0",
      "bottom 1",
      "bottom 2",
    ]);
  });

  it("leaves short unchanged runs between changes unfolded", () => {
    const lines = [
      { kind: "add" as const, text: "x" },
      same("1"),
      same("2"),
      same("3"),
      same("4"),
      same("5"),
      { kind: "add" as const, text: "y" },
    ];
    expect(foldUnchanged(lines).every((row) => row.kind === "line")).toBe(true);
  });
});
