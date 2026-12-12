/**
 * The keyboard walk of the graph canvas and the sheet's relation to the centre: pure helpers.
 */

import { describe, expect, it } from "vitest";

import type { GraphNode } from "@/graph/mapping";
import { centerRelation } from "@/routes/graph/use-center-relation";
import { nodeDescription, walkOrder } from "@/routes/graph/graph-walk";

function node(id: string, citations: number, overrides: Partial<GraphNode> = {}): GraphNode {
  return { id, title: id.toUpperCase(), year: 2020, status: "ready", in_library: true, primary_type: null, in_library_citations: citations, ...overrides };
}

describe("walkOrder", () => {
  it("visits the centre first, then by in-library citations, ties by title", () => {
    const order = walkOrder([node("b", 3), node("c", 9), node("a", 3), node("centre", 0)], "centre");
    expect(order.map((n) => n.id)).toEqual(["centre", "c", "a", "b"]);
    expect(walkOrder([node("x", 1), node("y", 2)], null).map((n) => n.id)).toEqual(["y", "x"]);
  });

  it("describes a paper for the live region", () => {
    expect(nodeDescription(node("p", 4, { status: "needs_pdf" }))).toBe("P, 2020, 4 cited in library, needs PDF");
    expect(nodeDescription(node("q", 0, { year: null, title: null }))).toBe("(untitled), 0 cited in library");
  });
});

describe("centerRelation", () => {
  const edges = [
    { source: "c", target: "ref", types: ["builds_on"] },
    { source: "citer", target: "c", types: [] },
    { source: "ref", target: "citer", types: ["supports"] },
  ];

  it("finds how the centre and a paper cite each other", () => {
    expect(centerRelation(edges, "c", "ref")).toEqual({ kind: "reference", types: ["builds_on"] });
    expect(centerRelation(edges, "c", "citer")).toEqual({ kind: "citing", types: [] });
  });

  it("is null for the centre itself, without a centre, or without a direct edge", () => {
    expect(centerRelation(edges, "c", "c")).toBeNull();
    expect(centerRelation(edges, null, "ref")).toBeNull();
    expect(centerRelation([edges[2]!], "c", "ref")).toBeNull();
  });
});
