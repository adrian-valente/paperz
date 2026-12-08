/**
 * Unit tests for the pure "by year" lane layout (`src/graph/lane-layout.ts`): no overlapping node
 * boxes on generated graphs of a few hundred (and ~2k) nodes, years strictly increasing left to
 * right with a trailing "unknown" column, column headers, the center pinned to the top lane of
 * its column, barycenter ordering reducing edge crossings, and determinism. No canvas involved.
 */

import { describe, expect, it } from "vitest";

import {
  LANE_COLUMN_WIDTH,
  LANE_CROSSING_ITERATIONS,
  LANE_ROW_HEIGHT,
  UNKNOWN_YEAR_LABEL,
  computeLaneLayout,
  laneHeaderElement,
  planLaneLayout,
  type LaneEdge,
  type LaneNode,
} from "@/graph/lane-layout";
import {
  CENTER_NODE_DIAMETER,
  drawnDiameter,
  MAX_NODE_DIAMETER,
  MIN_NODE_DIAMETER,
  toElements,
  type GraphNode,
} from "@/graph/mapping";

/** The largest node as drawn (the ego centre, ring included). */
const DRAWN_CENTER = drawnDiameter(CENTER_NODE_DIAMETER);

/** Deterministic PRNG (LCG) so generated graphs are reproducible. */
function lcg(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state * 1664525 + 1013904223) >>> 0;
    return state / 2 ** 32;
  };
}

interface Box {
  x: number;
  y: number;
  d: number;
}

/** True when two axis-aligned boxes (center + diameter) intersect. */
function boxesIntersect(a: Box, b: Box): boolean {
  return Math.abs(a.x - b.x) < (a.d + b.d) / 2 && Math.abs(a.y - b.y) < (a.d + b.d) / 2;
}

/**
 * All overlapping pairs, via an x-sorted sweep (boxes are at most `DRAWN_CENTER` wide, so
 * the inner loop can stop once the x distance exceeds that) — near-linear instead of O(n²)
 * expects, which keeps the ~2k-node test fast.
 */
function findOverlaps(boxes: readonly Box[]): [number, number][] {
  const sorted = boxes.map((box, index) => ({ ...box, index })).sort((a, b) => a.x - b.x || a.y - b.y);
  const overlaps: [number, number][] = [];
  for (let i = 0; i < sorted.length; i++) {
    const a = sorted[i]!;
    for (let j = i + 1; j < sorted.length; j++) {
      const b = sorted[j]!;
      if (b.x - a.x >= DRAWN_CENTER) break; // no later box can reach a in x
      if (boxesIntersect(a, b)) overlaps.push([a.index, b.index]);
    }
  }
  return overlaps;
}

function generatedGraph(nodeCount: number, seed = 42): { nodes: LaneNode[]; edges: LaneEdge[] } {
  const rand = lcg(seed);
  const nodes: LaneNode[] = Array.from({ length: nodeCount }, (_, i) => ({
    id: `n${i}`,
    year: rand() < 0.15 ? null : 1990 + Math.floor(rand() * 30),
    diameter: drawnDiameter(MIN_NODE_DIAMETER + Math.floor(rand() * (MAX_NODE_DIAMETER + 1))),
  }));
  const edges: LaneEdge[] = [];
  // A chain plus scattered extra edges (deterministic).
  for (let i = 1; i < nodeCount; i++) edges.push({ source: `n${i}`, target: `n${i - 1}` });
  for (let i = 0; i < 2 * nodeCount; i++) {
    const source = `n${Math.floor(rand() * nodeCount)}`;
    const target = `n${Math.floor(rand() * nodeCount)}`;
    if (source !== target) edges.push({ source, target });
  }
  return { nodes, edges };
}

function layoutBoxes(nodes: readonly LaneNode[], layout: ReturnType<typeof computeLaneLayout>): Box[] {
  return nodes.map((node) => {
    const position = layout.positions.get(node.id)!;
    return { x: position.x, y: position.y, d: node.diameter };
  });
}

function expectNoOverlaps(boxes: readonly Box[]): void {
  expect(findOverlaps(boxes)).toEqual([]);
}

describe("computeLaneLayout — no overlaps", () => {
  it("never intersects node boxes on a generated graph of 300 nodes", () => {
    const { nodes, edges } = generatedGraph(300);
    const layout = computeLaneLayout(nodes, edges);
    expect(layout.positions.size).toBe(300);
    expectNoOverlaps(layoutBoxes(nodes, layout));
  });

  it("never intersects node boxes on a ~2k-node graph (design §9.2 scale), including max-size nodes", () => {
    const { nodes, edges } = generatedGraph(2000, 7);
    const maxed = nodes.map((node) => ({ ...node, diameter: DRAWN_CENTER }));
    const layout = computeLaneLayout(maxed, edges, { centerId: "n0" });
    expect(layout.positions.size).toBe(2000);
    expectNoOverlaps(layoutBoxes(maxed, layout));
  });

  it("lays out a single node and an empty graph", () => {
    const single = computeLaneLayout([{ id: "a", year: 2020, diameter: 20 }], []);
    expect(single.positions.get("a")).toEqual({ x: 0, y: 0 });
    expect(single.columns.map((c) => c.label)).toEqual(["2020"]);
    const empty = computeLaneLayout([], []);
    expect(empty.positions.size).toBe(0);
    expect(empty.columns).toEqual([]);
    expect(empty.headers).toEqual([]);
  });
});

describe("computeLaneLayout — year columns", () => {
  it("puts years in strictly increasing x order, left to right, one column per year", () => {
    const { nodes, edges } = generatedGraph(200, 3);
    const layout = computeLaneLayout(nodes, edges);
    const xByYear = new Map<number, Set<number>>();
    for (const node of nodes) {
      if (node.year == null) continue;
      const x = layout.positions.get(node.id)!.x;
      const set = xByYear.get(node.year) ?? new Set<number>();
      set.add(x);
      xByYear.set(node.year, set);
    }
    const years = [...xByYear.keys()].sort((a, b) => a - b);
    // one x per year, and x grows with the year
    for (const year of years) expect(xByYear.get(year)!.size).toBe(1);
    for (let i = 1; i < years.length; i++) {
      expect(xByYear.get(years[i]!)!.values().next().value!).toBeGreaterThan(
        xByYear.get(years[i - 1]!)!.values().next().value!,
      );
    }
    // columns are LANE_COLUMN_WIDTH apart, first column at x = 0
    expect(xByYear.get(years[0]!)!.values().next().value!).toBe(0);
    expect(xByYear.get(years.at(-1)!)!.values().next().value!).toBe((years.length - 1) * LANE_COLUMN_WIDTH);
  });

  it("puts papers without a year in a trailing 'unknown' column, right of every year", () => {
    const { nodes, edges } = generatedGraph(150, 11);
    expect(nodes.some((n) => n.year == null)).toBe(true);
    const layout = computeLaneLayout(nodes, edges);
    const knownXs = nodes.filter((n) => n.year != null).map((n) => layout.positions.get(n.id)!.x);
    const unknownXs = nodes.filter((n) => n.year == null).map((n) => layout.positions.get(n.id)!.x);
    expect(unknownXs.length).toBeGreaterThan(0);
    const maxKnown = Math.max(...knownXs);
    for (const x of unknownXs) expect(x).toBeGreaterThan(maxKnown);
    // the unknown column is the last column and has an "unknown" header
    const lastColumn = layout.columns.at(-1)!;
    expect(lastColumn.key).toBe("unknown");
    expect(lastColumn.label).toBe(UNKNOWN_YEAR_LABEL);
    expect(layout.headers.at(-1)!.label).toBe(UNKNOWN_YEAR_LABEL);
  });

  it("omits the unknown column when every paper has a year, and handles all-unknown graphs", () => {
    const dated = computeLaneLayout(
      [
        { id: "a", year: 2001, diameter: 20 },
        { id: "b", year: 2000, diameter: 20 },
      ],
      [],
    );
    expect(dated.columns.map((c) => c.key)).toEqual([2000, 2001]);
    expect(dated.headers.map((h) => h.label)).toEqual(["2000", "2001"]);

    const undated = computeLaneLayout([{ id: "a", year: null, diameter: 20 }], []);
    expect(undated.columns).toHaveLength(1);
    expect(undated.columns[0]!.key).toBe("unknown");
    expect(undated.positions.get("a")!.x).toBe(0);
  });

  it("draws one header per column at the column x, all in one row a lane above the tallest column", () => {
    const { nodes, edges } = generatedGraph(120, 5);
    const layout = computeLaneLayout(nodes, edges);
    expect(layout.headers).toHaveLength(layout.columns.length);
    const top = Math.min(...[...layout.positions.values()].map((position) => position.y));
    for (const column of layout.columns) {
      const header = layout.headers.find((h) => h.id === `year-header-${String(column.key)}`)!;
      expect(header.label).toBe(column.label);
      expect(header.position.x).toBe(column.x);
      expect(header.position.y).toBe(top - LANE_ROW_HEIGHT);
    }
  });

  it("centres every column on y = 0", () => {
    const { nodes, edges } = generatedGraph(120, 5);
    const layout = computeLaneLayout(nodes, edges);
    for (const column of layout.columns) {
      const ys = column.nodeIds.map((id) => layout.positions.get(id)!.y);
      expect(Math.min(...ys) + Math.max(...ys)).toBeCloseTo(0, 9);
    }
  });

  it("keeps the lanes wider and taller than any drawn node, ring included", () => {
    expect(LANE_ROW_HEIGHT).toBeGreaterThan(DRAWN_CENTER);
    expect(LANE_COLUMN_WIDTH).toBeGreaterThan(DRAWN_CENTER);
  });
});

describe("computeLaneLayout — lanes, center and crossings", () => {
  it("spreads nodes of one year across distinct lanes (row height apart)", () => {
    const nodes: LaneNode[] = Array.from({ length: 10 }, (_, i) => ({ id: `n${i}`, year: 2010, diameter: 30 }));
    const layout = computeLaneLayout(nodes, []);
    const ys = nodes.map((n) => layout.positions.get(n.id)!.y).sort((a, b) => a - b);
    for (let i = 1; i < ys.length; i++) expect(ys[i]! - ys[i - 1]!).toBe(LANE_ROW_HEIGHT);
    expect(layout.columns).toHaveLength(1);
  });

  it("pins the ego center to the top lane of its column", () => {
    const { nodes, edges } = generatedGraph(200, 13);
    const centerNode = nodes.find((n) => n.year != null)!;
    const layout = computeLaneLayout(nodes, edges, { centerId: centerNode.id });
    const column = layout.columns.find((c) => c.key === centerNode.year)!;
    expect(column.nodeIds[0]).toBe(centerNode.id);
    const columnYs = column.nodeIds.map((id) => layout.positions.get(id)!.y);
    expect(layout.positions.get(centerNode.id)!.y).toBe(Math.min(...columnYs));
  });

  it("reorders lanes by barycenter to avoid a crossing", () => {
    // Column 2000: a1 above a2; column 2001: edges a1->b2, a2->b1 cross unless b2 moves above b1.
    const nodes: LaneNode[] = [
      { id: "a1", year: 2000, diameter: 20 },
      { id: "a2", year: 2000, diameter: 20 },
      { id: "b1", year: 2001, diameter: 20 },
      { id: "b2", year: 2001, diameter: 20 },
    ];
    const edges: LaneEdge[] = [
      { source: "a1", target: "b2" },
      { source: "a2", target: "b1" },
    ];
    const layout = computeLaneLayout(nodes, edges, { iterations: LANE_CROSSING_ITERATIONS });
    expect(layout.positions.get("b2")!.y).toBeLessThan(layout.positions.get("b1")!.y);
  });

  it("is deterministic: same input, same layout", () => {
    const { nodes, edges } = generatedGraph(250, 17);
    const first = computeLaneLayout(nodes, edges, { centerId: "n3" });
    const second = computeLaneLayout(nodes, edges, { centerId: "n3" });
    expect([...first.positions.entries()]).toEqual([...second.positions.entries()]);
    expect(first.columns).toEqual(second.columns);
    expect(first.headers).toEqual(second.headers);
  });
});

describe("planLaneLayout / laneHeaderElement", () => {
  function makeGraphNode(overrides: Partial<GraphNode> = {}): GraphNode {
    return {
      id: "node-1",
      title: "A Paper",
      year: 2020,
      primary_type: { key: "method", name: "Method" },
      status: "ready",
      in_library_citations: 2,
      ...overrides,
    };
  }

  it("plans positions for every node element and header elements for every column", () => {
    const nodes = [
      makeGraphNode({ id: "a", year: 2020 }),
      makeGraphNode({ id: "b", year: 2020 }),
      makeGraphNode({ id: "c", year: 2020 }),
      makeGraphNode({ id: "d", year: null }),
    ];
    const edges = [
      { source: "b", target: "a", types: ["uses_method"] },
      { source: "c", target: "a", types: [] },
    ];
    const elements = toElements(nodes, edges, { showLabels: true, centerId: "a" });
    const plan = planLaneLayout(elements, { centerId: "a" });
    for (const node of nodes) expect(plan.positions[node.id]).toBeDefined();
    expect(Object.keys(plan.positions)).toHaveLength(nodes.length);
    expect(plan.columns.map((c) => c.label)).toEqual(["2020", UNKNOWN_YEAR_LABEL]);
    expect(plan.headers.map((h) => h.label)).toEqual(["2020", UNKNOWN_YEAR_LABEL]);
    // x grows with the year; the unknown column is last
    expect(plan.positions.a!.x).toBe(0);
    expect(plan.positions.d!.x).toBe(LANE_COLUMN_WIDTH);
    // a, b and c share the 2020 column but not a lane; the center is on the top lane
    const columnYs = [plan.positions.a!, plan.positions.b!, plan.positions.c!].map((p) => p.y);
    expect(new Set(columnYs).size).toBe(3);
    expect(plan.positions.a!.y).toBe(Math.min(...columnYs));
  });

  it("builds non-interactive header elements positioned above their column", () => {
    const header = laneHeaderElement({ id: "year-header-2020", label: "2020", position: { x: 200, y: -100 } });
    expect(header.data).toMatchObject({ id: "year-header-2020", kind: "year-header", label: "2020" });
    expect(header.position).toEqual({ x: 200, y: -100 });
    expect(header.selectable).toBe(false);
    expect(header.grabbable).toBe(false);
    expect(header.classes).toBe("year-header");
  });
});
