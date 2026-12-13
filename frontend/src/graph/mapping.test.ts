/**
 * Unit tests for the pure graph mapping (`src/graph/mapping.ts`): node size/color/dashed border,
 * the ego center marking, edge colors and ids, and the per-type edge filter. No canvas
 * involved — the Cytoscape instance lives behind the adapter. The by-year lane layout itself is
 * tested in `lane-layout.test.ts`.
 */

import { describe, expect, it } from "vitest";

import type { components } from "@/api/schema";
import { UNCLASSIFIED_EDGE_COLOR, citationTypeColor } from "@/graph/citation-type-colors";
import { UNKNOWN_PAPER_TYPE_COLOR, paperTypeColor } from "@/graph/paper-type-colors";
import {
  ANIMATE_NODE_THRESHOLD,
  CENTER_NODE_DIAMETER,
  LABEL_NODE_THRESHOLD,
  MAX_NODE_DIAMETER,
  MIN_NODE_DIAMETER,
  PROMINENT_LABEL_COUNT,
  citationTypesInGraph,
  defaultEdgeTypeFilter,
  edgeId,
  edgeRole,
  prominentNodeIds,
  referenceDiameter,
  shortTitle,
  filterGraph,
  hasUnclassifiedEdges,
  isEdgeVisible,
  nodeDiameter,
  toElements,
  toggleEdgeType,
  type GraphEdge,
  type GraphNode,
  type LocalGraphResponse,
} from "@/graph/mapping";

type TypeRef = components["schemas"]["TypeRef"];

function makeNode(overrides: Partial<GraphNode> = {}): GraphNode {
  return {
    id: "node-1",
    title: "A Paper",
    year: 2020,
    primary_type: { key: "method", name: "Method / tool / algorithm" } satisfies TypeRef,
    status: "ready",
    in_library: true,
    in_library_citations: 0,
    ...overrides,
  };
}

function makeEdge(overrides: Partial<GraphEdge> = {}): GraphEdge {
  return { source: "node-1", target: "node-2", types: ["uses_method"], ...overrides };
}

describe("nodeDiameter", () => {
  it("scales with the square root of in-library citations and clamps to the bounds", () => {
    expect(nodeDiameter(0)).toBe(MIN_NODE_DIAMETER);
    expect(nodeDiameter(1)).toBeGreaterThan(nodeDiameter(0));
    expect(nodeDiameter(100)).toBeGreaterThan(nodeDiameter(10));
    expect(nodeDiameter(100_000)).toBe(MAX_NODE_DIAMETER);
    expect(nodeDiameter(-5)).toBe(MIN_NODE_DIAMETER);
  });
});

describe("referenceDiameter", () => {
  it("is smaller than the library node with the same citations, and still scales with them", () => {
    for (const citations of [0, 1, 9, 100, 100_000]) {
      expect(referenceDiameter(citations)).toBeLessThan(nodeDiameter(citations));
    }
    expect(referenceDiameter(100)).toBeGreaterThan(referenceDiameter(0));
    expect(referenceDiameter(100_000)).toBeLessThanOrEqual(MAX_NODE_DIAMETER - 22);
    expect(referenceDiameter(-5)).toBeGreaterThanOrEqual(MIN_NODE_DIAMETER - 6);
  });
});

describe("toElements", () => {
  const nodes = [
    makeNode({ id: "n1", primary_type: { key: "method" }, status: "ready", in_library_citations: 9 }),
    makeNode({ id: "n2", primary_type: null, status: "needs_pdf", title: "Needs PDF paper" }),
  ];
  const edges = [
    makeEdge({ source: "n1", target: "n2", types: ["uses_method", "builds_on"] }),
    makeEdge({ source: "n2", target: "n1", types: [] }),
  ];

  it("maps node color to the primary type and dashes needs_pdf nodes", () => {
    const elements = toElements(nodes, edges, { showLabels: true });
    const n1 = elements.find((el) => el.data.id === "n1");
    const n2 = elements.find((el) => el.data.id === "n2");
    expect(n1?.data.color).toBe(paperTypeColor("method"));
    expect(n1?.data.borderStyle).toBe("solid");
    expect(n2?.data.color).toBe(UNKNOWN_PAPER_TYPE_COLOR);
    expect(n2?.data.borderStyle).toBe("dashed");
    expect(n2?.data.needsPdf).toBe(true);
  });

  it("flags reference nodes (not in the library) with a smaller diameter", () => {
    const withRef = [...nodes, makeNode({ id: "ref", in_library: false, in_library_citations: 9, status: "unprocessed" })];
    const elements = toElements(withRef, edges, { showLabels: true });
    const lib = elements.find((el) => el.data.id === "n1");
    const ref = elements.find((el) => el.data.id === "ref");
    expect(lib?.data.reference).toBe(false);
    expect(lib?.data.diameter).toBe(nodeDiameter(9));
    expect(ref?.data.reference).toBe(true);
    expect(ref?.data.diameter).toBe(referenceDiameter(9));
    expect(ref!.data.diameter).toBeLessThan(lib!.data.diameter);
  });

  it("sizes nodes from in-library citations and labels them when small", () => {
    const elements = toElements(nodes, edges, { showLabels: true });
    const n1 = elements.find((el) => el.data.id === "n1");
    const n2 = elements.find((el) => el.data.id === "n2");
    expect(n1?.data.diameter).toBe(nodeDiameter(9));
    expect(n1?.data.label).toBe("A Paper");
    expect(n2?.data.label).toBe("Needs PDF paper");
  });

  it("colors edges by their first citation type and grays unclassified edges", () => {
    const elements = toElements(nodes, edges, { showLabels: true });
    const e1 = elements.find((el) => el.data.id === edgeId(edges[0]!));
    const e2 = elements.find((el) => el.data.id === edgeId(edges[1]!));
    expect(e1?.data.color).toBe(citationTypeColor("uses_method"));
    expect(e1?.data.types).toEqual(["uses_method", "builds_on"]);
    expect(e2?.data.color).toBe(UNCLASSIFIED_EDGE_COLOR);
    expect(e2?.data.unclassified).toBe(true);
  });

  it("drops labels above the label threshold even when showLabels is set", () => {
    const many = Array.from({ length: LABEL_NODE_THRESHOLD + 1 }, (_, i) => makeNode({ id: `n${i}` }));
    const elements = toElements(many, [], { showLabels: true });
    expect(elements.every((el) => el.data.label === "")).toBe(true);
  });

  it("keeps labels at the threshold and drops edges with missing endpoints", () => {
    const atThreshold = Array.from({ length: LABEL_NODE_THRESHOLD }, (_, i) => makeNode({ id: `n${i}` }));
    const elements = toElements(atThreshold, [makeEdge({ source: "n0", target: "missing" })], {
      showLabels: true,
    });
    expect(elements.filter((el) => el.data.kind === "node").every((el) => el.data.label !== "")).toBe(true);
    expect(elements.some((el) => el.data.kind === "edge")).toBe(false);
  });
});

describe("toElements — ego center", () => {
  it("marks the center node with isCenter and a minimum diameter, other nodes not", () => {
    const nodes = [makeNode({ id: "c", in_library_citations: 0 }), makeNode({ id: "o", in_library_citations: 4 })];
    const elements = toElements(nodes, [], { showLabels: true, centerId: "c" });
    const center = elements.find((el) => el.data.id === "c");
    const other = elements.find((el) => el.data.id === "o");
    expect(center?.data.isCenter).toBe(true);
    expect(center?.data.diameter).toBe(CENTER_NODE_DIAMETER); // raised above the size-based value
    expect(center?.data.label).toBe("A Paper");
    expect(other?.data.isCenter).toBe(false);
    expect(other?.data.diameter).toBe(nodeDiameter(4));
    // without a centerId nothing is marked
    const plain = toElements(nodes, [], { showLabels: true });
    expect(plain.every((el) => el.data.isCenter === false)).toBe(true);
  });

  it("keeps the center label visible even above the label threshold", () => {
    const many = Array.from({ length: LABEL_NODE_THRESHOLD + 1 }, (_, i) => makeNode({ id: i === 0 ? "c" : `n${i}` }));
    const elements = toElements(many, [], { showLabels: true, centerId: "c" });
    const center = elements.find((el) => el.data.id === "c");
    const other = elements.find((el) => el.data.id === "n1");
    expect(center?.data.label).toBe("A Paper");
    expect(other?.data.label).toBe("");
  });
});

describe("edge filter", () => {
  const edges = [
    makeEdge({ source: "a", target: "b", types: ["uses_method"] }),
    makeEdge({ source: "a", target: "c", types: ["builds_on", "uses_method"] }),
    makeEdge({ source: "b", target: "c", types: [] }),
  ];
  const response: LocalGraphResponse = {
    nodes: [makeNode({ id: "a" }), makeNode({ id: "b" }), makeNode({ id: "c" })],
    edges,
    truncated: false,
    node_cap: 2000,
  };

  it("hides edges whose types are all toggled off, keeps multi-type edges while one type is on", () => {
    const filter = toggleEdgeType(defaultEdgeTypeFilter(), "uses_method");
    expect(isEdgeVisible(edges[0]!, filter)).toBe(false);
    expect(isEdgeVisible(edges[1]!, filter)).toBe(true);
    expect(isEdgeVisible(edges[2]!, filter)).toBe(true);
    const filtered = filterGraph(response, filter);
    expect(filtered.edges.map((e) => edgeId(e))).toEqual(["a->c", "b->c"]);
    expect(filtered.nodes).toHaveLength(3);
  });

  it("hides unclassified edges only when the unclassified toggle is off", () => {
    const on = defaultEdgeTypeFilter();
    const off = { ...on, showUnclassified: false };
    expect(isEdgeVisible(edges[2]!, on)).toBe(true);
    expect(isEdgeVisible(edges[2]!, off)).toBe(false);
    expect(filterGraph(response, off).edges).toHaveLength(2);
  });

  it("toggling twice restores the default", () => {
    const twice = toggleEdgeType(toggleEdgeType(defaultEdgeTypeFilter(), "background"), "background");
    expect(twice.hiddenTypes.size).toBe(0);
  });
});

describe("graph edge type helpers", () => {
  it("collects the types present in the graph and detects unclassified edges", () => {
    const edges = [
      makeEdge({ types: ["uses_data", "supports"] }),
      makeEdge({ types: [] }),
      makeEdge({ types: ["uses_data"] }),
    ];
    expect(citationTypesInGraph(edges).sort()).toEqual(["supports", "uses_data"]);
    expect(hasUnclassifiedEdges(edges)).toBe(true);
    expect(hasUnclassifiedEdges([makeEdge({ types: ["background"] })])).toBe(false);
  });
});

describe("performance thresholds", () => {
  it("drops labels at a smaller graph size than layout animation", () => {
    expect(ANIMATE_NODE_THRESHOLD).toBeGreaterThan(LABEL_NODE_THRESHOLD);
  });
});

describe("toElements — style data", () => {
  it("carries the token keys the stylesheet colours by", () => {
    const elements = toElements(
      [makeNode({ id: "a", primary_type: { key: "theory" } }), makeNode({ id: "b", primary_type: null })],
      [makeEdge({ source: "a", target: "b", types: ["supports", "background"] }), makeEdge({ source: "b", target: "a", types: [] })],
      { showLabels: true },
    );
    const data = (id: string) => elements.find((el) => el.data.id === id)?.data;
    expect(data("a")?.typeKey).toBe("theory");
    expect(data("b")?.typeKey).toBeNull();
    expect(data("a->b")?.citeKey).toBe("supports");
    expect(data("b->a")?.citeKey).toBeNull();
  });

  it("gives edges their role around the ego centre", () => {
    expect(edgeRole({ source: "c", target: "x" }, "c")).toBe("reference");
    expect(edgeRole({ source: "x", target: "c" }, "c")).toBe("citing");
    expect(edgeRole({ source: "x", target: "y" }, "c")).toBe("neighbour");
    expect(edgeRole({ source: "x", target: "y" }, null)).toBe("library");
    const elements = toElements([makeNode({ id: "c" }), makeNode({ id: "x" })], [makeEdge({ source: "c", target: "x" })], {
      showLabels: true,
      centerId: "c",
    });
    expect(elements.find((el) => el.data.id === "c->x")?.data.role).toBe("reference");
  });

  it("labels only the most-cited nodes (prominent) and shortens titles to their head", () => {
    const nodes = Array.from({ length: PROMINENT_LABEL_COUNT + 3 }, (_, i) =>
      makeNode({ id: `n${i}`, in_library_citations: i, title: `Paper ${i}` }),
    );
    const prominent = prominentNodeIds(nodes);
    expect(prominent.size).toBe(PROMINENT_LABEL_COUNT);
    expect(prominent.has(`n${PROMINENT_LABEL_COUNT + 2}`)).toBe(true);
    // Uncited papers are never prominent, and neither are references (not in the library).
    expect(prominent.has("n0")).toBe(false);
    const withRef = [...nodes, makeNode({ id: "ref", in_library: false, in_library_citations: 1000 })];
    expect(prominentNodeIds(withRef).has("ref")).toBe(false);
    const top = `n${PROMINENT_LABEL_COUNT + 2}`;
    const elements = toElements(nodes, [], { showLabels: true, centerId: top });
    // The centre has its own label rule and is not counted among the prominent: the next one is.
    expect(elements.find((el) => el.data.id === top)?.data.prominent).toBe(false);
    expect(elements.filter((el) => el.data.prominent === true)).toHaveLength(PROMINENT_LABEL_COUNT);
    expect(shortTitle("BERT: Pre-training of Deep Bidirectional Transformers")).toBe("BERT");
    expect(shortTitle("Attention Is All You Need")).toBe("Attention Is All You Need");
    expect(shortTitle("A very long head that is not an acronym at all: and more")).toBe(
      "A very long head that is not an acronym at all: and more",
    );
    expect(shortTitle(null)).toBe("(untitled)");
  });

  it("names nobody prominent above the label threshold", () => {
    const many = Array.from({ length: LABEL_NODE_THRESHOLD + 1 }, (_, i) => makeNode({ id: `n${i}`, in_library_citations: i }));
    expect(toElements(many, [], { showLabels: true }).some((el) => el.data.prominent === true)).toBe(false);
  });
});
