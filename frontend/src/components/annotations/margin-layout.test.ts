/**
 * Margin-note placement (A6): level with the highlight when possible, stacked downward with an
 * 8 px gap, never overlapping, pulled back up at the bottom of the page's band, the selected card
 * exactly level with its highlight, and the cards that cannot fit summed up.
 */

import { layoutMarginNotes, type MarginItem } from "@/components/annotations/margin-layout";

const item = (id: string, desired: number, height = 60): MarginItem => ({ id, desired, height });

function placed(items: MarginItem[], tops: Map<string, number>): Array<[number, number]> {
  return items
    .filter((entry) => tops.has(entry.id))
    .map((entry) => [tops.get(entry.id)!, tops.get(entry.id)! + entry.height] as [number, number])
    .sort((a, b) => a[0] - b[0]);
}

describe("layoutMarginNotes", () => {
  it("keeps every card level with its highlight when nothing collides", () => {
    const items = [item("a", 100), item("b", 300)];
    const layout = layoutMarginNotes(items, { limit: 1000 });
    expect(layout.tops.get("a")).toBe(100);
    expect(layout.tops.get("b")).toBe(300);
    expect(layout.overflow).toEqual([]);
    expect(layout.summaryTop).toBeNull();
  });

  it("pushes a colliding card down with an 8 px gap", () => {
    const items = [item("a", 100), item("b", 120), item("c", 130)];
    const layout = layoutMarginNotes(items, { limit: 1000 });
    expect(layout.tops.get("a")).toBe(100);
    expect(layout.tops.get("b")).toBe(168);
    expect(layout.tops.get("c")).toBe(236);
  });

  it("never overlaps, in any order of input", () => {
    const items = [item("c", 400, 90), item("a", 380, 40), item("b", 390, 120), item("d", 10, 30)];
    const layout = layoutMarginNotes(items, { limit: 1000 });
    const spans = placed(items, layout.tops);
    for (let i = 1; i < spans.length; i += 1) expect(spans[i]![0]).toBeGreaterThanOrEqual(spans[i - 1]![1] + 8);
  });

  it("pulls the stack back up from the bottom of the band", () => {
    const items = [item("a", 900), item("b", 910)];
    const layout = layoutMarginNotes(items, { limit: 1000 });
    expect(layout.tops.get("b")).toBe(940);
    expect(layout.tops.get("a")).toBe(872);
  });

  it("puts the selected card exactly level with its highlight and moves the others", () => {
    const items = [item("a", 100), item("b", 120)];
    const layout = layoutMarginNotes(items, { limit: 1000, selectedId: "b" });
    expect(layout.tops.get("b")).toBe(120);
    expect(layout.tops.get("a")).toBe(52);
  });

  it("sums up the cards that do not fit, never the selected one", () => {
    const items = [item("a", 0, 100), item("b", 10, 100), item("c", 20, 100), item("d", 30, 100)];
    const layout = layoutMarginNotes(items, { limit: 300, selectedId: "d" });
    expect(layout.tops.has("d")).toBe(true);
    expect(layout.overflow.length).toBeGreaterThan(0);
    expect(layout.overflow).not.toContain("d");
    expect(layout.summaryTop).not.toBeNull();
    const spans = placed(items, layout.tops);
    expect(spans.at(-1)![1] + 8).toBeLessThanOrEqual(layout.summaryTop!);
    expect(layout.summaryTop! + 20).toBeLessThanOrEqual(300);
  });

  it("lists the left-out cards in reading order", () => {
    const items = [item("a", 0, 100), item("b", 10, 100), item("c", 20, 100), item("d", 30, 100)];
    const layout = layoutMarginNotes(items, { limit: 250 });
    expect(layout.overflow).toEqual(["c", "d"]);
    expect([...layout.tops.keys()]).toEqual(["a", "b"]);
  });
});
