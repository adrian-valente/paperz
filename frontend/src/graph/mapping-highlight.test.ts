/**
 * Unit tests for the label highlight in the graph mapping: `toElements` marks
 * nodes carrying the highlighted label (`label_ids` on the node payload) as not dimmed and all
 * others as `dimmed`; without a highlight nothing is dimmed. The dimming itself is a
 * data-driven stylesheet rule in `graph-style.ts` (`node[?dimmed]`), so it applies
 * identically in the fcose and by-year layouts.
 */

import { describe, expect, it } from "vitest";

import type { components } from "@/api/schema";
import { isNodeHighlighted, toElements, type GraphNode } from "@/graph/mapping";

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

const NODE_A = makeNode({ id: "n-a", title: "A", label_ids: ["label-1", "label-2"] });
const NODE_B = makeNode({ id: "n-b", title: "B", label_ids: ["label-2"] });
const NODE_C = makeNode({ id: "n-c", title: "C", label_ids: [] });
const NODE_D = makeNode({ id: "n-d", title: "D" }); // label_ids optional (older payload)
const NODES: GraphNode[] = [NODE_A, NODE_B, NODE_C, NODE_D];

function nodeData(id: string, elements: ReturnType<typeof toElements>) {
  const element = elements.find((el) => el.data.kind === "node" && el.data.id === id);
  if (element == null) throw new Error(`no node element ${id}`);
  const data = element.data as { dimmed: boolean; highlighted: boolean };
  return { dimmed: data.dimmed, highlighted: data.highlighted };
}

describe("isNodeHighlighted", () => {
  it("is true only when the node carries the label", () => {
    expect(isNodeHighlighted(NODE_A, "label-1")).toBe(true);
    expect(isNodeHighlighted(NODE_B, "label-1")).toBe(false);
    expect(isNodeHighlighted(NODE_A, null)).toBe(false);
  });
});

describe("toElements — label highlight", () => {
  it("dims the nodes without the highlighted label, keeps the others at full opacity", () => {
    const elements = toElements(NODES, [], { showLabels: true, highlightLabelId: "label-1" });
    expect(nodeData("n-a", elements)).toEqual({ dimmed: false, highlighted: true });
    expect(nodeData("n-b", elements)).toEqual({ dimmed: true, highlighted: false });
    expect(nodeData("n-c", elements)).toEqual({ dimmed: true, highlighted: false });
    expect(nodeData("n-d", elements)).toEqual({ dimmed: true, highlighted: false });
  });

  it("dims nothing when no label is highlighted", () => {
    for (const highlightLabelId of [null, undefined] as const) {
      const elements = toElements(NODES, [], { showLabels: true, highlightLabelId });
      for (const node of NODES) {
        expect(nodeData(node.id, elements).dimmed).toBe(false);
        expect(nodeData(node.id, elements).highlighted).toBe(false);
      }
    }
  });

  it("keeps the other node data intact while dimming (color, size, center)", () => {
    const elements = toElements(NODES, [], {
      showLabels: true,
      centerId: "n-b",
      highlightLabelId: "label-2",
    });
    const center = elements.find((el) => el.data.id === "n-b");
    expect(center?.data.isCenter).toBe(true);
    expect(center?.data.dimmed).toBe(false); // n-b carries label-2
    expect(center?.data.color).toBe("#8b5cf6"); // method
    const other = nodeData("n-a", elements);
    expect(other.dimmed).toBe(false); // n-a also carries label-2
    expect(nodeData("n-c", elements).dimmed).toBe(true);
  });
});
