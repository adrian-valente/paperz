/**
 * The real {@link GraphAdapter}: one Cytoscape instance on a container element, with the fcose
 * and dagre layouts registered. All styling is data-driven — `toElements` puts `color`,
 * `diameter`, `borderStyle` and `label` in each element's `data`, and the stylesheet below maps
 * them — so the mapping stays unit-testable without a canvas.
 *
 * Performance (design §9.2, usable up to ~2k nodes): element updates go through `cy.batch`, and
 * the caller disables layout animation above `ANIMATE_NODE_THRESHOLD` nodes.
 */

import cytoscape from "cytoscape";
import dagre from "cytoscape-dagre";
import type { DagreLayoutOptions } from "cytoscape-dagre";
import fcose from "cytoscape-fcose";
import type { FcoseLayoutOptions } from "cytoscape-fcose";

import type { GraphAdapterFactory, GraphLayoutName } from "@/graph/adapter";
import { makeYearColumnX, type GraphElement } from "@/graph/mapping";

cytoscape.use(fcose);
cytoscape.use(dagre);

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
    tapHandler?.(String(event.target.id()));
  });
  cy.on("tap", (event) => {
    if (event.target === cy) tapHandler?.(null);
  });

  return {
    setElements(elements: readonly GraphElement[]) {
      // One batched update: no style recalculation or rendering per element on large graphs.
      cy.batch(() => {
        cy.elements().remove();
        cy.add([...elements]);
      });
    },

    runLayout(layout: GraphLayoutName, options: { animate: boolean }) {
      const animate = options.animate;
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
        cy.layout(fcoseOptions).run();
        return;
      }
      // "By year": dagre ranks the citation DAG (sources above targets), and the transform snaps
      // each node's x to its publication-year column, so the graph reads as a timeline. cytoscape-
      // dagre cannot pin ranks per node, hence the transform instead of a rank attribute.
      const yearX = makeYearColumnX(cy.nodes().toArray().map((node) => node.data("year") as number | null));
      const dagreOptions: DagreLayoutOptions = {
        name: "dagre",
        rankDir: "TB",
        animate,
        animationDuration: animate ? 400 : 0,
        fit: true,
        padding: 40,
        nodeSep: 40,
        rankSep: 90,
        transform: (node, pos) => ({ x: yearX(node.data("year") as number | null), y: pos.y }),
      };
      cy.layout(dagreOptions).run();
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
