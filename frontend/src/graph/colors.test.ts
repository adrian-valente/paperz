/**
 * Palette tests: the six default paper types and seven default citation types (design §6.5) each
 * have a distinct color, and unknown/unset keys fall back to the neutral colors.
 */

import { describe, expect, it } from "vitest";

import {
  DEFAULT_CITATION_TYPES,
  UNCLASSIFIED_EDGE_COLOR,
  UNKNOWN_CITATION_TYPE_COLOR,
  citationTypeColor,
  citationTypeLabel,
  edgeColor,
} from "@/graph/citation-type-colors";
import {
  DEFAULT_PAPER_TYPES,
  UNKNOWN_PAPER_TYPE_COLOR,
  paperTypeColor,
  paperTypeLabel,
} from "@/graph/paper-type-colors";

describe("paper type palette", () => {
  it("covers the seven default types with distinct colors", () => {
    expect(DEFAULT_PAPER_TYPES.map((type) => type.key).sort()).toEqual(
      ["experiment", "method", "observation", "opinion", "proof", "review", "theory"].sort(),
    );
    const colors = DEFAULT_PAPER_TYPES.map((type) => type.color);
    expect(new Set(colors).size).toBe(colors.length);
  });

  it("falls back to gray for null or unknown keys", () => {
    expect(paperTypeColor(null)).toBe(UNKNOWN_PAPER_TYPE_COLOR);
    expect(paperTypeColor(undefined)).toBe(UNKNOWN_PAPER_TYPE_COLOR);
    expect(paperTypeColor("custom_type")).toBe(UNKNOWN_PAPER_TYPE_COLOR);
    expect(paperTypeColor("review")).toBe(DEFAULT_PAPER_TYPES.find((t) => t.key === "review")?.color);
  });

  it("prefers the TypeRef name and falls back to the key label", () => {
    expect(paperTypeLabel("method", "My custom name")).toBe("My custom name");
    expect(paperTypeLabel("method", null)).toBe("Method / tool / algorithm");
    expect(paperTypeLabel("custom", null)).toBe("custom");
    expect(paperTypeLabel(null, null)).toBe("Unclassified");
  });
});

describe("citation type palette", () => {
  it("covers the seven default types with distinct colors", () => {
    expect(DEFAULT_CITATION_TYPES.map((type) => type.key).sort()).toEqual(
      [
        "background",
        "builds_on",
        "compares_against",
        "contradicts",
        "supports",
        "uses_data",
        "uses_method",
      ].sort(),
    );
    const colors = DEFAULT_CITATION_TYPES.map((type) => type.color);
    expect(new Set(colors).size).toBe(colors.length);
  });

  it("colors an edge by its first type and typeless edges gray", () => {
    expect(edgeColor(["uses_data", "supports"])).toBe(citationTypeColor("uses_data"));
    expect(edgeColor([])).toBe(UNCLASSIFIED_EDGE_COLOR);
    expect(citationTypeColor("custom")).toBe(UNKNOWN_CITATION_TYPE_COLOR);
    expect(citationTypeLabel("contradicts")).toBe("Contradicts");
    expect(citationTypeLabel("custom")).toBe("custom");
  });
});
