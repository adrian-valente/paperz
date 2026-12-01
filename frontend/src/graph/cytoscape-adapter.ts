/**
 * The real {@link GraphAdapter}: one Cytoscape instance on a container element, with the fcose
 * layout registered and the "by year" layout computed by the pure lane layout in
 * `lane-layout.ts` (fed to Cytoscape's `preset` layout). All styling is data-driven —
 * `toElements` puts `color`, `diameter`, `borderStyle`, `label` and `isCenter` in each element's
 * `data`, and the stylesheet below maps them — so the mapping stays unit-testable without a
 * canvas.
 *
 * Performance (design §9.2, usable up to ~2k nodes): element updates go through `cy.batch`, the
 * caller disables layout animation above `ANIMATE_NODE_THRESHOLD` nodes, and the lane layout is
 * O(iterations · (n + m)).
 */

import cytoscape from "cytoscape";
import fcose from "cytoscape-fcose";
import type { FcoseLayoutOptions } from "cytoscape-fcose";

import type { GraphAdapterFactory, GraphLayoutName } from "@/graph/adapter";
import { laneHeaderElement, planLaneLayout } from "@/graph/lane-layout";
import type { GraphElement } from "@/graph/mapping";

cytoscape.use(fcose);

/** Static stylesheet: node/edge appearance comes entirely from element `data`. (Cytoscape's
 * style typings are stricter than the runtime JSON, hence the cast.) */
const STYLESHEET = [
  {
    selector: "node",
    style: {
      "background-color": "data(color)",
      "border-color": "data(color)",
      "border-width": 2,
      "border-style": "data(borderStyle)",
      width: "data(diameter)",
      height: "data(diameter)",
      label: "data(label)",
      "font-size": 10,
      color: "#374151",
      "text-wrap": "wrap",
      "text-max-width": 140,
      "text-valign": "bottom",
      "text-margin-y": 4,
    },
  },
  {
    selector: "node:selected",
    style: {
      "border-width": 4,
      "border-color": "#111827",
      "background-blacken": -0.15,
    },
  },
  {
    // Sprint 3 (T36) label highlight: nodes outside the highlighted label are dimmed (the
    // highlighted ones keep full opacity). Data-driven, so it applies in both layouts.
    selector: "node[?dimmed]",
    style: {
      opacity: 0.2,
      "border-opacity": 0.2,
      "text-opacity": 0.2,
    },
  },
  {
    // The ego center: thick dark outline (halo) and an always-visible bold label with a light
    // text background so it reads on top of edges.
    selector: "node[?isCenter]",
    style: {
      "border-width": 6,
      "border-color": "#111827",
      "font-size": 12,
      "font-weight": "bold",
      color: "#111827",
      "text-background-color": "#ffffff",
      "text-background-opacity": 0.75,
      "text-background-padding": 2,
      "text-background-shape": "roundrectangle",
      "z-index": 10,
    },
  },
  {
    // Year column headers of the by-year lane layout: plain axis labels, not interactive.
    selector: "node.year-header",
    style: {
      "background-opacity": 0,
      "border-width": 0,
      width: 12,
      height: 12,
      label: "data(label)",
      "font-size": 13,
      "font-weight": "bold",
      color: "#6b7280",
      "text-valign": "bottom",
      "text-margin-y": 8,
      events: "no",
    },
  },
  {
    selector: "edge",
    style: {
      width: 2,
      "line-color": "data(color)",
      "target-arrow-color": "data(color)",
      "target-arrow-shape": "triangle",
      "arrow-scale": 1.2,
      "curve-style": "bezier",
      opacity: 0.85,
    },
  },
  {
    selector: "edge:selected",
    style: { width: 4, opacity: 1 },
  },
] as unknown as cytoscape.StylesheetJson;

/** Create the adapter on `container`. */
export const createCytoscapeAdapter: GraphAdapterFactory = (container) => {
  const cy = cytoscape({
    container,
    elements: [],
    style: STYLESHEET,
    wheelSensitivity: 0.2,
    minZoom: 0.05,
    maxZoom: 4,
  });

  let tapHandler: ((nodeId: string | null) => void) | null = null;
  cy.on("tap", "node", (event) => {
    // Year headers are nodes to Cytoscape; only real paper nodes open the side panel.
    if (event.target.data("kind") === "node") tapHandler?.(String(event.target.id()));
  });
  cy.on("tap", (event) => {
    if (event.target === cy) tapHandler?.(null);
  });

  let currentElements: readonly GraphElement[] = [];

  /** Center the viewport on `nodeId` (the ego center), animated when layouts animate. */
  const focusNode = (nodeId: string, animate: boolean) => {
    const node = cy.$id(nodeId);
    if (node.empty()) return;
    if (animate) {
      cy.animate({ center: { eles: node } }, { duration: 400 });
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
          // Fewer iterations on big graphs; fcose still produces a usable layout.
          numIter: cy.nodes().length > 500 ? 800 : 2500,
        };
        const run = cy.layout(fcoseOptions);
        if (centerId != null) run.one("layoutstop", () => focusNode(centerId, animate));
        run.run();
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
      const presetOptions: cytoscape.PresetLayoutOptions = {
        name: "preset",
        // NodePositionFunction receives the node id.
        positions: (nodeId) => plan.positions[nodeId] ?? { x: 0, y: 0 },
        fit: true,
        padding: 48,
        animate,
        animationDuration: animate ? 400 : 0,
      };
      const run = cy.layout(presetOptions);
      if (centerId != null) run.one("layoutstop", () => focusNode(centerId, animate));
      run.run();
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
        if (nodeId != null) cy.$id(nodeId).select();
      });
    },

    fit() {
      cy.fit(undefined, 40);
    },

    destroy() {
      tapHandler = null;
      cy.destroy();
    },
  };
};
