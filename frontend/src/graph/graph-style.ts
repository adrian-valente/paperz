/**
 * The Cytoscape stylesheet of the graph view (slide 06), built from a resolved
 * {@link GraphPalette} so the canvas follows the theme: `cytoscape-adapter.ts` applies it at
 * creation and again whenever the theme changes (a restyle, never a layout run). Pure (no
 * Cytoscape import), so it is unit-tested without a canvas.
 *
 * Appearance (slide 06):
 * - Nodes are filled with their paper type's token colour, ringed by a 2 px gap in the canvas
 *   colour so they read on top of edges; needs-PDF nodes are a 30 % tint with a dashed ring.
 * - Quiet labels: only the centre (serif), the most-cited (`prominent`), the selected, hovered
 *   and keyboard-focused nodes are labelled, outlined in the canvas colour. `labelScale` draws
 *   them larger in model units when a layout opens zoomed out (`labelScaleFor`, `viewport.ts`),
 *   so they read at their designed size (12 px, the centre's 15, the years' 13); zoomed out past
 *   that, the quiet labels are hidden rather than shrunk below 11 px. The by-year lanes (`lanes`)
 *   put the centre's label beside it, like the others, since the lane below is taken.
 * - The ego centre carries a double accent halo (outline ring + soft underlay).
 * - Edges take their first citation type's token colour, without arrowheads (direction reads
 *   from the layout and the sheet); references of the centre are drawn stronger than the papers
 *   citing it; the selected node's edges come forward.
 *
 * Data-driven selectors only (`typeKey`, `citeKey`, `needsPdf`, `role`, …, set by `mapping.ts`);
 * keys without a token fall back to the hex `data(color)`.
 */

import type { GraphPalette } from "@/graph/graph-palette";
import { CENTER_NODE_DIAMETER, DRAWN_MAX_DIAMETER, DRAWN_MIN_DIAMETER, MIN_NODE_DIAMETER } from "@/graph/mapping";

export interface GraphStyleRule {
  selector: string;
  style: Record<string, string | number>;
}

/** Size of the labels in px at zoom 1 (model units: they scale with the zoom like the nodes). */
const LABEL_FONT_SIZE = 12;
const CENTER_FONT_SIZE = 15;
const YEAR_FONT_SIZE = 13;
/** Quiet labels smaller than this on screen are hidden, not drawn illegibly. */
export const MIN_LABEL_SCREEN_PX = 11;

export interface GraphStyleOptions {
  /** Labels drawn this much larger in model units (≥ 1; `labelScaleFor` of the opening zoom). */
  labelScale?: number;
  /** The by-year lane layout is shown. */
  lanes?: boolean;
}

/** Quote a data value for a Cytoscape attribute selector. */
function quoted(value: string): string {
  return JSON.stringify(value);
}

export function buildGraphStylesheet(palette: GraphPalette, options: GraphStyleOptions = {}): GraphStyleRule[] {
  const scale = Math.max(1, options.labelScale ?? 1);
  const lanes = options.lanes ?? false;
  const label = {
    label: "data(shortLabel)",
    color: palette.ink,
  };
  // What the user points at names itself at any zoom.
  const named = { ...label, "min-zoomed-font-size": 0 };
  return [
    {
      selector: "node",
      style: {
        "background-color": "data(color)",
        "border-color": palette.bg,
        "border-width": 2,
        "border-style": "solid",
        // The mapping's diameters (14–56, the centre 72) drawn at the deck's sizes (8–36).
        width: `mapData(diameter, ${MIN_NODE_DIAMETER}, ${CENTER_NODE_DIAMETER}, ${DRAWN_MIN_DIAMETER}, ${DRAWN_MAX_DIAMETER})`,
        height: `mapData(diameter, ${MIN_NODE_DIAMETER}, ${CENTER_NODE_DIAMETER}, ${DRAWN_MIN_DIAMETER}, ${DRAWN_MAX_DIAMETER})`,
        label: "",
        "font-family": palette.fontSans,
        "font-size": LABEL_FONT_SIZE * scale,
        "font-weight": 500,
        color: palette.ink2,
        "text-outline-color": palette.bg,
        "text-outline-width": 3 * scale,
        "text-outline-opacity": 1,
        "text-wrap": "ellipsis",
        "text-max-width": 170 * scale,
        "text-halign": "right",
        "text-valign": "center",
        "text-margin-x": 6 * scale,
        // Zoomed out, labels disappear rather than shrink below a readable size.
        "min-zoomed-font-size": MIN_LABEL_SCREEN_PX,
      },
    },
    ...Object.entries(palette.types).flatMap(([key, color]): GraphStyleRule[] => [
      { selector: `node[typeKey = ${quoted(key)}]`, style: { "background-color": color } },
      { selector: `node[?needsPdf][typeKey = ${quoted(key)}]`, style: { "border-color": color } },
    ]),
    { selector: "node[!typeKey]", style: { "background-color": palette.typeNone } },
    {
      // Needs PDF: a tint of the type colour inside a dashed ring of the full colour.
      selector: "node[?needsPdf]",
      style: { "background-opacity": 0.3, "border-style": "dashed", "border-width": 1.5 },
    },
    { selector: "node[?needsPdf][!typeKey]", style: { "border-color": palette.typeNone } },
    { selector: "node[?prominent]", style: { label: "data(shortLabel)" } },
    {
      // Reference nodes (papers not in the library): faded, and drawn smaller by the mapping's
      // diameter — in both themes and every layout, since it is element data, not layout state.
      selector: "node[?reference]",
      style: { opacity: 0.45 },
    },
    {
      // Label highlight: nodes outside the highlighted label are dimmed.
      selector: "node[?dimmed]",
      style: { opacity: 0.2 },
    },
    {
      // A reference node outside the highlighted label: dimmed on top of being faded.
      selector: "node[?dimmed][?reference]",
      style: { opacity: 0.12 },
    },
    {
      // The ego centre: a gap, an accent ring and a soft accent halo, and the only serif label.
      selector: "node[?isCenter]",
      style: {
        ...label,
        "border-width": 3,
        "border-color": palette.bg,
        "border-style": "solid",
        "background-opacity": 1,
        "outline-width": 2,
        "outline-color": palette.accent,
        "outline-opacity": 0.75,
        "outline-offset": 2,
        "underlay-color": palette.accent,
        "underlay-padding": 14,
        "underlay-opacity": 0.08,
        "underlay-shape": "ellipse",
        "font-family": palette.fontSerif,
        "font-size": CENTER_FONT_SIZE * scale,
        "font-weight": 600,
        "text-outline-width": 4 * scale,
        ...(lanes
          ? { "text-halign": "right", "text-valign": "center", "text-margin-x": 10 * scale, "text-margin-y": 0 }
          : { "text-halign": "center", "text-valign": "bottom", "text-margin-x": 0, "text-margin-y": 10 * scale }),
        "min-zoomed-font-size": 0,
        "z-index": 10,
      },
    },
    { selector: "node.hover", style: { ...named, "z-index": 20 } },
    {
      // Keyboard walk (Tab / arrows on the canvas): the focused paper is ringed and named.
      selector: "node.focused",
      style: {
        ...named,
        "outline-width": 2,
        "outline-color": palette.focus,
        "outline-opacity": 1,
        "outline-offset": 3,
        "outline-style": "dashed",
        "z-index": 20,
      },
    },
    {
      selector: "node:selected",
      style: {
        ...named,
        "font-weight": 600,
        "outline-width": 2.5,
        "outline-color": palette.ink,
        "outline-opacity": 1,
        "outline-offset": 1,
        "outline-style": "solid",
        "z-index": 30,
      },
    },
    {
      // Year columns of the by-year lane layout: plain axis labels, not interactive.
      selector: "node.year-header",
      style: {
        "background-opacity": 0,
        "border-width": 0,
        "outline-width": 0,
        "underlay-opacity": 0,
        width: 12,
        height: 12,
        label: "data(label)",
        // The timeline's axis: always shown, at least at its designed size when fitted.
        "font-size": YEAR_FONT_SIZE * scale,
        "font-weight": 600,
        "min-zoomed-font-size": 0,
        color: palette.ink2,
        "text-halign": "center",
        "text-valign": "center",
        "text-margin-x": 0,
        "text-margin-y": 0,
        events: "no",
      },
    },
    {
      selector: "edge",
      style: {
        width: 1.2,
        "line-color": "data(color)",
        "target-arrow-shape": "none",
        "curve-style": "bezier",
        opacity: 0.55,
      },
    },
    ...Object.entries(palette.cites).map(
      ([key, color]): GraphStyleRule => ({
        selector: `edge[citeKey = ${quoted(key)}]`,
        style: { "line-color": color },
      }),
    ),
    {
      selector: "edge[?unclassified]",
      style: { "line-color": palette.unclassified },
    },
    { selector: 'edge[role = "reference"]', style: { width: 1.6, opacity: 0.8 } },
    { selector: 'edge[role = "citing"]', style: { width: 1, opacity: 0.4 } },
    { selector: 'edge[role = "neighbour"]', style: { width: 1, opacity: 0.3 } },
    { selector: "edge.incident", style: { width: 2, opacity: 1, "z-index": 5 } },
    { selector: "edge:selected", style: { width: 3, opacity: 1 } },
  ];
}
