/**
 * The graph's Cytoscape stylesheet and its palette (sprint 5, slide 06): every default paper type
 * and citation type is coloured from the palette read off the theme tokens (so a theme change is
 * a restyle), keys without a token keep the mapping's `data(color)`, and the quiet-label, centre,
 * needs-PDF and selection rules are present; the by-year ego viewport is computed up front. No
 * canvas: the stylesheet and the viewport are plain data.
 */

import { describe, expect, it } from "vitest";

import { TOKEN_PAPER_TYPES } from "@/components/primitives/paper-type-tokens";
import {
  CITATION_TYPE_TOKENS,
  FALLBACK_PALETTE,
  citationTypeCssColor,
  paperTypeCssColor,
  readGraphPalette,
  type GraphPalette,
} from "@/graph/graph-palette";
import { buildGraphStylesheet, type GraphStyleRule } from "@/graph/graph-style";
import { egoViewport } from "@/graph/viewport";

const DARK: GraphPalette = {
  ...FALLBACK_PALETTE,
  bg: "#1d1b18",
  ink: "#eee9e0",
  types: { ...FALLBACK_PALETTE.types, method: "#8db3da" },
  cites: { ...FALLBACK_PALETTE.cites, builds_on: "#9ccb86" },
};

function rule(sheet: GraphStyleRule[], selector: string): GraphStyleRule["style"] {
  const found = sheet.find((candidate) => candidate.selector === selector);
  if (found == null) throw new Error(`no rule for ${selector}`);
  return found.style;
}

describe("buildGraphStylesheet", () => {
  it("colours every token paper type and citation type from the palette", () => {
    const sheet = buildGraphStylesheet(DARK);
    for (const key of TOKEN_PAPER_TYPES) {
      expect(rule(sheet, `node[typeKey = "${key}"]`)["background-color"]).toBe(DARK.types[key]);
    }
    for (const key of Object.keys(CITATION_TYPE_TOKENS)) {
      expect(rule(sheet, `edge[citeKey = "${key}"]`)["line-color"]).toBe(DARK.cites[key]);
    }
    expect(rule(sheet, `node[typeKey = "method"]`)["background-color"]).toBe("#8db3da");
    expect(rule(sheet, `edge[citeKey = "builds_on"]`)["target-arrow-color"]).toBe("#9ccb86");
    // Unknown keys fall back to the mapping's colour; unclassified to the palette.
    expect(rule(sheet, "node")["background-color"]).toBe("data(color)");
    expect(rule(sheet, "node[!typeKey]")["background-color"]).toBe(DARK.typeNone);
    expect(rule(sheet, "edge[?unclassified]")["line-color"]).toBe(DARK.unclassified);
  });

  it("rings nodes in the canvas colour and keeps labels quiet", () => {
    const sheet = buildGraphStylesheet(DARK);
    const node = rule(sheet, "node");
    expect(node["border-color"]).toBe("#1d1b18");
    expect(node["text-outline-color"]).toBe("#1d1b18");
    expect(node.label).toBe("");
    for (const selector of ["node[?prominent]", "node.hover", "node.focused", "node:selected", "node[?isCenter]"]) {
      expect(rule(sheet, selector).label).toBe("data(shortLabel)");
    }
  });

  it("draws the centre with an accent halo and the serif label, needs-PDF dashed", () => {
    const sheet = buildGraphStylesheet(FALLBACK_PALETTE);
    const center = rule(sheet, "node[?isCenter]");
    expect(center["outline-color"]).toBe(FALLBACK_PALETTE.accent);
    expect(center["underlay-color"]).toBe(FALLBACK_PALETTE.accent);
    expect(center["font-family"]).toBe(FALLBACK_PALETTE.fontSerif);
    expect(rule(sheet, "node[?needsPdf]")["border-style"]).toBe("dashed");
    expect(rule(sheet, `node[?needsPdf][typeKey = "review"]`)["border-color"]).toBe(FALLBACK_PALETTE.types.review);
    expect(rule(sheet, "node[?dimmed]").opacity).toBe(0.2);
    expect(rule(sheet, "node.year-header").events).toBe("no");
  });

  it("weighs the centre's references over the papers citing it", () => {
    const sheet = buildGraphStylesheet(FALLBACK_PALETTE);
    expect(Number(rule(sheet, 'edge[role = "reference"]').opacity)).toBeGreaterThan(
      Number(rule(sheet, 'edge[role = "citing"]').opacity),
    );
    expect(rule(sheet, "edge.incident").opacity).toBe(1);
  });
});

describe("graph palette", () => {
  it("reads the resolved tokens of the root, with fallbacks for empty variables", () => {
    const root = document.createElement("div");
    root.style.setProperty("--color-bg", "#101010");
    root.style.setProperty("--color-type-method", "#abcdef");
    root.style.setProperty("--color-cite-compares", "#123456");
    document.body.append(root);
    const palette = readGraphPalette(root);
    expect(palette.bg).toBe("#101010");
    expect(palette.types.method).toBe("#abcdef");
    // compares_against reads --color-cite-compares.
    expect(palette.cites.compares_against).toBe("#123456");
    expect(palette.ink).toBe(FALLBACK_PALETTE.ink);
    expect(palette.types.theory).toBe(FALLBACK_PALETTE.types.theory);
    root.remove();
  });

  it("gives the DOM legend the token variables, and the hex palette for keys without one", () => {
    expect(citationTypeCssColor("compares_against")).toBe("var(--color-cite-compares)");
    expect(citationTypeCssColor("custom_type")).toMatch(/^#|^hsl|^rgb/);
    expect(paperTypeCssColor("method")).toBe("var(--color-type-method)");
    expect(paperTypeCssColor(null)).toBe("var(--color-type-none)");
  });
});

describe("egoViewport", () => {
  const bounds = { maxFitZoom: 1.25, minZoom: 0.6, margin: 10 };

  it("fits the points, centred on the centre, within the zoom bounds", () => {
    const points = [
      { x: 0, y: 0 },
      { x: 180, y: 80 },
    ];
    const { zoom, pan } = egoViewport(points, { x: 90, y: 40 }, 400, 200, bounds);
    // 400 / (180 + 20) = 2 and 200 / (80 + 20) = 2 → capped at 1.25.
    expect(zoom).toBe(1.25);
    expect(pan).toEqual({ x: 200 - 90 * 1.25, y: 100 - 40 * 1.25 });
  });

  it("never opens below the minimum zoom on a wide timeline", () => {
    const points = Array.from({ length: 30 }, (_, i) => ({ x: i * 200, y: 0 }));
    const { zoom, pan } = egoViewport(points, { x: 3000, y: 0 }, 1200, 800, bounds);
    expect(zoom).toBe(0.6);
    expect(pan.x).toBe(600 - 3000 * 0.6);
  });
});
