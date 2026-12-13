/**
 * The graph's Cytoscape stylesheet and its palette (slide 06): every default paper type
 * and citation type is coloured from the palette read off the theme tokens (so a theme change is
 * a restyle), keys without a token keep the mapping's `data(color)`, and the quiet-label, centre,
 * needs-PDF and selection rules are present, edges have no arrowheads, labels are sized for the
 * opening zoom; the by-year viewport is fitted up front. No canvas: the stylesheet and the
 * viewport are plain data.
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
import { buildGraphStylesheet, MIN_LABEL_SCREEN_PX, type GraphStyleRule } from "@/graph/graph-style";
import { fitViewport, labelScaleFor, MAX_LABEL_SCALE } from "@/graph/viewport";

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
    // No arrowheads (slide 06): direction reads from the layout and the sheet.
    expect(rule(sheet, "edge")["target-arrow-shape"]).toBe("none");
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
    // Reference nodes (not in the library) are faded, and dimmer still under a highlight.
    expect(rule(sheet, "node[?reference]").opacity).toBe(0.45);
    expect(rule(sheet, "node[?dimmed][?reference]").opacity).toBe(0.12);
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

describe("label sizes", () => {
  it("draws labels larger in model units when the view opens zoomed out, hiding them below 11 px", () => {
    const plain = buildGraphStylesheet(FALLBACK_PALETTE);
    expect(rule(plain, "node")["font-size"]).toBe(12);
    expect(rule(plain, "node")["min-zoomed-font-size"]).toBe(MIN_LABEL_SCREEN_PX);
    const scaled = buildGraphStylesheet(FALLBACK_PALETTE, { labelScale: 2 });
    expect(rule(scaled, "node")["font-size"]).toBe(24);
    expect(rule(scaled, "node")["text-max-width"]).toBe(340);
    expect(rule(scaled, "node[?isCenter]")["font-size"]).toBe(30);
    expect(rule(scaled, "node.year-header")["font-size"]).toBe(26);
    // What the user points at is named at any zoom; the years always show.
    expect(rule(scaled, "node.hover")["min-zoomed-font-size"]).toBe(0);
    expect(rule(scaled, "node:selected")["min-zoomed-font-size"]).toBe(0);
    expect(rule(scaled, "node.year-header")["min-zoomed-font-size"]).toBe(0);
  });

  it("puts the centre's label beside it in the by-year lanes, below it in the force layout", () => {
    expect(rule(buildGraphStylesheet(FALLBACK_PALETTE), "node[?isCenter]")["text-valign"]).toBe("bottom");
    const lanes = rule(buildGraphStylesheet(FALLBACK_PALETTE, { lanes: true }), "node[?isCenter]");
    expect(lanes["text-halign"]).toBe("right");
    expect(lanes["text-valign"]).toBe("center");
  });

  it("scales labels by the inverse of the opening zoom, at least 1, capped", () => {
    expect(labelScaleFor(1.25)).toBe(1);
    expect(labelScaleFor(1)).toBe(1);
    expect(labelScaleFor(0.5)).toBe(2);
    // Rounded up: 12 px × 1.45 × 0.7 ≥ 12 px on screen.
    expect(labelScaleFor(0.7)).toBe(1.45);
    expect(12 * labelScaleFor(0.7) * 0.7).toBeGreaterThanOrEqual(12);
    expect(labelScaleFor(0.05)).toBe(MAX_LABEL_SCALE);
    expect(labelScaleFor(0)).toBe(1);
  });
});

describe("fitViewport", () => {
  const insets = { top: 72, right: 0, bottom: 48, left: 0 };

  it("fits every point inside the canvas minus the insets, centred there", () => {
    const points = [
      { x: 0, y: 0 },
      { x: 180, y: 80 },
    ];
    const { zoom, pan } = fitViewport(points, 400, 320, { maxZoom: 4, margin: 10, insets });
    // 400 / (180 + 20) = 2 and (320 - 120) / (80 + 20) = 2.
    expect(zoom).toBe(2);
    expect(pan).toEqual({ x: 200 - 90 * 2, y: 72 + 100 - 40 * 2 });
  });

  it("never zooms past the maximum, and opens a wide timeline whole", () => {
    expect(fitViewport([{ x: 0, y: 0 }], 400, 400, { maxZoom: 1.25, margin: 10, insets }).zoom).toBe(1.25);
    const timeline = Array.from({ length: 14 }, (_, i) => ({ x: i * 120, y: (i % 5) * 52 }));
    const { zoom, pan } = fitViewport(timeline, 1200, 900, { maxZoom: 1.25, margin: 32, insets });
    const left = pan.x + 0 * zoom;
    const right = pan.x + 13 * 120 * zoom;
    expect(left).toBeGreaterThanOrEqual(0);
    expect(right).toBeLessThanOrEqual(1200);
    expect(zoom).toBeCloseTo(1200 / (13 * 120 + 64), 5);
  });

  it("opens a timeline too long for the window at the minimum zoom, on the focus", () => {
    const timeline = Array.from({ length: 30 }, (_, i) => ({ x: i * 120, y: 0 }));
    const focus = { x: 20 * 120, y: 0 };
    const { zoom, pan } = fitViewport(timeline, 600, 500, { maxZoom: 1.25, minZoom: 0.4, focus, margin: 32, insets });
    expect(zoom).toBe(0.4);
    // The focus sits in the middle of the canvas horizontally; vertically the row fits, centred.
    expect(pan.x + focus.x * zoom).toBe(300);
    expect(pan.y).toBe(72 + (500 - 120) / 2);
    // Near the end of the timeline, the view stops at its last column (no empty band).
    const late = fitViewport(timeline, 600, 500, { maxZoom: 1.25, minZoom: 0.4, focus: { x: 29 * 120, y: 0 }, margin: 32, insets });
    expect(late.pan.x + (29 * 120 + 32) * late.zoom).toBeCloseTo(600, 9);
  });
});
