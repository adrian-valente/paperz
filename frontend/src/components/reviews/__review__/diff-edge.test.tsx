/**
 * Adversarial review tests (T35, focus (c)): `diffLines` / `DiffView` on the edge cases —
 * empty, identical, one-sided, trailing newline, and a large input (a full-rebuild review page
 * can be thousands of lines; the LCS table is O(n*m) in time AND memory, so this also acts as a
 * canary for the large case).
 */
import { screen } from "@testing-library/react";

import { diffLines, hasChanges } from "@/components/admin/diff";
import { DiffView } from "@/components/reviews/diff-view";
import { installDomStubs } from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

describe("diffLines edge cases", () => {
  it("empty vs empty is no lines (not one empty line)", () => {
    expect(diffLines("", "")).toEqual([]);
    expect(hasChanges("", "")).toBe(false);
  });

  it("identical texts produce only 'same' lines", () => {
    const out = diffLines("a\nb\nc", "a\nb\nc");
    expect(out).toEqual([
      { kind: "same", text: "a" },
      { kind: "same", text: "b" },
      { kind: "same", text: "c" },
    ]);
    expect(hasChanges("a\nb\nc", "a\nb\nc")).toBe(false);
  });

  it("one-sided diffs are pure adds / pure removes", () => {
    expect(diffLines("", "x\ny")).toEqual([
      { kind: "add", text: "x" },
      { kind: "add", text: "y" },
    ]);
    expect(diffLines("x\ny", "")).toEqual([
      { kind: "remove", text: "x" },
      { kind: "remove", text: "y" },
    ]);
  });

  it("a trailing newline is a real empty last line", () => {
    expect(diffLines("a\n", "a")).toEqual([
      { kind: "same", text: "a" },
      { kind: "remove", text: "" },
    ]);
    expect(hasChanges("a\n", "a")).toBe(true);
  });

  it("handles a large diff correctly (4000 lines, edits at both ends) within a sane time", () => {
    const n = 4000;
    const before = Array.from({ length: n }, (_, i) => `line ${i}`).join("\n");
    const after = before.replace("line 0", "TOP EDIT").replace(`line ${n - 1}`, "BOTTOM EDIT");
    const t0 = Date.now();
    const out = diffLines(before, after);
    const dt = Date.now() - t0;
    const counts = {
      same: out.filter((l) => l.kind === "same").length,
      add: out.filter((l) => l.kind === "add").length,
      remove: out.filter((l) => l.kind === "remove").length,
    };
    expect(counts).toEqual({ same: n - 2, add: 2, remove: 2 });
    expect(out).toHaveLength(n + 2);
    expect(out.some((l) => l.text === "TOP EDIT" && l.kind === "add")).toBe(true);
    expect(out.some((l) => l.text === "BOTTOM EDIT" && l.kind === "add")).toBe(true);
    // Canary for the O(n*m) table: 4000x4000 must stay well under a second in practice
    // (measured ~0.2-0.4s in Node; the quadratic memory is the real risk at ~10k+ lines).
    expect(dt).toBeLessThan(5000);
  });
});

describe("DiffView edge cases", () => {
  it("empty vs empty shows the 'both empty' note", async () => {
    renderWithProviders(<DiffView before="" after="" />);
    expect(await screen.findByText(/Both texts are empty/)).toBeInTheDocument();
  });

  it("identical texts render the lines with no add/remove markers", async () => {
    renderWithProviders(<DiffView before={"a\nb"} after={"a\nb"} />);
    const diff = await screen.findByLabelText("Diff");
    expect(diff).toHaveTextContent("a");
    expect(diff).toHaveTextContent("b");
    expect(diff.textContent).not.toContain("+");
    expect(diff.textContent).not.toContain("−");
  });
});
