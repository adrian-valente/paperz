/**
 * The real {@link GraphAdapter}: one Cytoscape instance on a container element, with the fcose
 * layout registered and the "by year" layout computed by the pure lane layout in
 * `lane-layout.ts` (fed to Cytoscape's `preset` layout). All styling is data-driven —
 * `toElements` puts `typeKey`, `citeKey`, `diameter`, `needsPdf`, `shortLabel`, `isCenter`, … in
 * each element's `data`, and the stylesheet of `graph-style.ts` maps them with the theme's
 * colours — so the mapping stays unit-testable without a canvas. `setPalette` restyles the
 * canvas when the theme changes without touching positions. The by-year layout opens fitted,
 * the whole timeline in view under the control capsule (`fitViewport`); every layout and the Fit
 * button size the labels for the zoom they open with (`labelScaleFor`), so they read at 12 px
 * at least, and zoomed out past that they are hidden rather than shrunk.
 *
 * This module (and Cytoscape with it) is loaded lazily by `load-adapter.ts`.
 *
 * Performance (design §9.2, usable up to ~2k nodes): element updates go through `cy.batch`, the
 * caller disables layout animation above `ANIMATE_NODE_THRESHOLD` nodes, large graphs pan and
 * zoom over a static texture, and the lane layout is O(iterations · (n + m)).
 */

import cytoscape from "cytoscape";
import fcose from "cytoscape-fcose";
import type { FcoseLayoutOptions } from "cytoscape-fcose";

import type { GraphAdapterFactory, GraphLayoutName } from "@/graph/adapter";
import type { GraphPalette } from "@/graph/graph-palette";
import { buildGraphStylesheet, type GraphStyleOptions } from "@/graph/graph-style";
import { LANE_COLUMN_WIDTH, laneHeaderElement, planLaneLayout } from "@/graph/lane-layout";
import { fitViewport, labelScaleFor, type Insets } from "@/graph/viewport";
import type { GraphElement } from "@/graph/mapping";

cytoscape.use(fcose);

/** Cytoscape's style typings are stricter than the runtime JSON, hence the cast. */
function stylesheet(palette: GraphPalette, options: GraphStyleOptions): cytoscape.StylesheetJson {
  return buildGraphStylesheet(palette, options) as unknown as cytoscape.StylesheetJson;
}

/** Duration of the zoom buttons' animation and of panning a focused node into view, in ms. */
const VIEWPORT_ANIMATION_MS = 180;

/** Zoom bounds of the user; fitting (layouts, the Fit button) never zooms past 1.25 so a small
 * graph keeps the nodes and labels near their designed size instead of filling the window. */
const MIN_ZOOM = 0.05;
const MAX_ZOOM = 4;
const MAX_FIT_ZOOM = 1.25;
/** Model-space margin around the lanes when fitting them (largest drawn node, ring included). */
const LANE_MARGIN = 32;
/** Canvas pixels the by-year fit keeps clear: the control capsule above, the zoom stack and the
 * counts below and at the left, room for the last column's labels at the right. */
const FIT_INSETS: Insets = { top: 72, right: 96, bottom: 48, left: 72 };
/** Year columns never open closer than this on screen (the years stay apart and the nodes
 * visible): a timeline too long for the window opens at this pitch around the ego centre. */
const MIN_COLUMN_PITCH_PX = 44;
const LANE_MIN_ZOOM = MIN_COLUMN_PITCH_PX / LANE_COLUMN_WIDTH;
/** The ego centre counts as centred within this many pixels of the middle. */
const CENTERED_PX = 24;

/** Create the adapter on `container`. */
export const createCytoscapeAdapter: GraphAdapterFactory = (container, options) => {
  const large = options.large ?? false;
  let palette = options.palette;
  let styleOptions: Required<GraphStyleOptions> = { labelScale: 1, lanes: false };
  const cy = cytoscape({
    container,
    elements: [],
    style: stylesheet(palette, styleOptions),
    wheelSensitivity: 0.2,
    minZoom: MIN_ZOOM,
    maxZoom: MAX_ZOOM,
    // Large graphs: pan and zoom over a cached texture, without edges, then redraw.
    textureOnViewport: large,
    hideEdgesOnViewport: large,
  });

  /** Restyles when the label size or the layout's label placement changes (not on every fit). */
  const applyStyle = (next: Required<GraphStyleOptions>) => {
    if (next.labelScale === styleOptions.labelScale && next.lanes === styleOptions.lanes) return;
    styleOptions = next;
    cy.style(stylesheet(palette, styleOptions));
  };

  let tapHandler: ((nodeId: string | null) => void) | null = null;
  cy.on("tap", "node", (event) => {
    // Year headers are nodes to Cytoscape; only real paper nodes open the side panel.
    if (event.target.data("kind") === "node") tapHandler?.(String(event.target.id()));
  });
  cy.on("tap", (event) => {
    if (event.target === cy) tapHandler?.(null);
  });
  // Every node names itself on hover (quiet labels otherwise).
  cy.on("mouseover", "node", (event) => {
    if (event.target.data("kind") !== "node") return;
    event.target.addClass("hover");
    container.style.cursor = "pointer";
  });
  cy.on("mouseout", "node", (event) => {
    event.target.removeClass("hover");
    container.style.cursor = "";
  });

  let currentElements: readonly GraphElement[] = [];

  /** Runs a layout whose `fit` is capped at {@link MAX_FIT_ZOOM}, then `onStop`. */
  const runCapped = (layout: cytoscape.Layouts, onStop?: () => void) => {
    cy.maxZoom(MAX_FIT_ZOOM);
    layout.one("layoutstop", () => {
      cy.maxZoom(MAX_ZOOM);
      onStop?.();
    });
    layout.run();
  };

  /** Center the viewport on `nodeId` (the ego center) after a force layout: a short pan when
   * layouts animate, nothing when it is already within a few pixels of the middle. */
  const focusNode = (nodeId: string, animate: boolean) => {
    const node = cy.$id(nodeId);
    if (node.empty()) return;
    const at = node.renderedPosition();
    if (Math.abs(at.x - cy.width() / 2) < CENTERED_PX && Math.abs(at.y - cy.height() / 2) < CENTERED_PX) return;
    if (animate) {
      cy.animate({ center: { eles: node } }, { duration: VIEWPORT_ANIMATION_MS });
    } else {
      cy.center(node);
    }
  };

  return {
    setElements(elements: readonly GraphElement[]) {
      currentElements = elements;
      // One batched update: no style recalculation or rendering per element on large graphs.
      // Also drops the by-year column headers; runLayout re-adds them when needed.
      cy.batch(() => {
        cy.elements().remove();
        cy.add([...elements]);
      });
    },

    runLayout(layout: GraphLayoutName, options: { animate: boolean; centerId?: string | null }) {
      const animate = options.animate;
      const centerId = options.centerId ?? null;
      if (layout === "fcose") {
        const fcoseOptions: FcoseLayoutOptions = {
          name: "fcose",
          quality: "default",
          randomize: true,
          animate,
          animationDuration: animate ? 400 : 0,
          fit: true,
          padding: 40,
          nodeSeparation: 90,
          // Room between a paper and its neighbours, for the small nodes and quiet labels.
          idealEdgeLength: 110,
          // Fewer iterations on big graphs; fcose still produces a usable layout.
          numIter: cy.nodes().length > 500 ? 800 : 2500,
        };
        applyStyle({ ...styleOptions, lanes: false });
        runCapped(cy.layout(fcoseOptions), () => {
          if (centerId != null) focusNode(centerId, animate);
          applyStyle({ labelScale: labelScaleFor(cy.zoom()), lanes: false });
        });
        return;
      }
      // "By year": the pure lane layout (lane-layout.ts) computes one column per year (unknown
      // last), non-overlapping lanes per column and a barycenter lane order that reduces edge
      // crossings; Cytoscape's preset layout just applies the positions, and the year columns
      // are drawn as header elements above each column.
      const plan = planLaneLayout(currentElements, { centerId });
      cy.batch(() => {
        cy.elements(".year-header").remove();
        for (const header of plan.headers) cy.add(laneHeaderElement(header));
      });
      // The whole timeline, years included, fitted under the capsule (or, too long for the
      // window, at a readable pitch around the centre); computed up front so the viewport moves
      // with the nodes (one animation) and the labels are sized for it.
      const viewport = fitViewport(
        [...Object.values(plan.positions), ...plan.headers.map((header) => header.position)],
        cy.width(),
        cy.height(),
        {
          maxZoom: MAX_FIT_ZOOM,
          minZoom: LANE_MIN_ZOOM,
          focus: centerId != null ? plan.positions[centerId] : null,
          margin: LANE_MARGIN,
          insets: FIT_INSETS,
        },
      );
      // Opened on the centre of a long timeline, the canvas's left edge falls between two years,
      // never across a year's header.
      const left = -viewport.pan.x / viewport.zoom;
      if (left > 0) {
        const between = (Math.floor(left / LANE_COLUMN_WIDTH) + 0.5) * LANE_COLUMN_WIDTH;
        viewport.pan.x = -between * viewport.zoom;
      }
      applyStyle({ labelScale: labelScaleFor(viewport.zoom), lanes: true });
      const presetOptions: cytoscape.PresetLayoutOptions = {
        name: "preset",
        // A map by node id. (A function would receive the node element, not its id, despite the
        // typings: every node landed at the origin.) Nodes without an entry keep their position:
        // the year headers, added above at theirs.
        positions: plan.positions,
        fit: false,
        zoom: viewport.zoom,
        pan: viewport.pan,
        animate,
        animationDuration: animate ? 400 : 0,
      };
      runCapped(cy.layout(presetOptions));
    },

    onTapNode(handler) {
      tapHandler = handler;
      return () => {
        if (tapHandler === handler) tapHandler = null;
      };
    },

    selectNode(nodeId: string | null) {
      cy.batch(() => {
        cy.elements().unselect();
        cy.edges(".incident").removeClass("incident");
        if (nodeId != null) {
          const node = cy.$id(nodeId);
          node.select();
          // The selected paper's citations come forward.
          node.connectedEdges().addClass("incident");
        }
      });
    },

    focusNode(nodeId: string | null) {
      cy.nodes(".focused").removeClass("focused");
      if (nodeId == null) return;
      const node = cy.$id(nodeId);
      if (node.empty()) return;
      node.addClass("focused");
      // Pan the node into view when it is outside the viewport (keyboard walk).
      const box = node.boundingBox({});
      const view = cy.extent();
      if (box.x1 < view.x1 || box.x2 > view.x2 || box.y1 < view.y1 || box.y2 > view.y2) {
        cy.animate({ center: { eles: node } }, { duration: VIEWPORT_ANIMATION_MS });
      }
    },

    setPalette(next: GraphPalette) {
      // A restyle only: positions, zoom and selection are untouched.
      palette = next;
      cy.style(stylesheet(palette, styleOptions));
    },

    zoomBy(factor: number, zoomOptions?: { animate?: boolean }) {
      const level = Math.min(cy.maxZoom(), Math.max(cy.minZoom(), cy.zoom() * factor));
      const renderedPosition = { x: cy.width() / 2, y: cy.height() / 2 };
      if (zoomOptions?.animate ?? true) {
        cy.stop(true);
        cy.animate({ zoom: { level, renderedPosition } }, { duration: VIEWPORT_ANIMATION_MS });
      } else {
        cy.zoom({ level, renderedPosition });
      }
    },

    fit() {
      if (styleOptions.lanes) {
        const points = cy.nodes().map((node) => node.position());
        const viewport = fitViewport(points, cy.width(), cy.height(), {
          maxZoom: MAX_FIT_ZOOM,
          margin: LANE_MARGIN,
          insets: FIT_INSETS,
        });
        cy.viewport({ zoom: viewport.zoom, pan: viewport.pan });
      } else {
        cy.maxZoom(MAX_FIT_ZOOM);
        cy.fit(undefined, 40);
        cy.maxZoom(MAX_ZOOM);
      }
      applyStyle({ ...styleOptions, labelScale: labelScaleFor(cy.zoom()) });
    },

    destroy() {
      tapHandler = null;
      cy.destroy();
    },
  };
};
