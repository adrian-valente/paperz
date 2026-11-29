/**
 * The thin adapter between the graph view and Cytoscape. The view (routes/graph) only talks to
 * this interface, so vitest can test the data mapping, filters and side panel with a fake
 * adapter and no canvas; the real implementation is `cytoscape-adapter.ts`.
 */

import type cytoscape from "cytoscape";

import type { GraphElement } from "@/graph/mapping";

/** Layouts offered by the layout switch (design §9.2). */
export type GraphLayoutName = "fcose" | "by-year";

export const GRAPH_LAYOUTS: readonly { name: GraphLayoutName; label: string }[] = [
  { name: "fcose", label: "Force (fcose)" },
  { name: "by-year", label: "By year" },
];

/** Handle over one Cytoscape instance mounted on a container element. */
export interface GraphAdapter {
  /** Replace all elements in one batched update (no per-element rendering on large graphs). */
  setElements(elements: readonly GraphElement[]): void;
  /** Run a layout over the current elements. `animate` is false above the size threshold;
   * `centerId` (ego scope) makes the initial viewport center on that paper. */
  runLayout(layout: GraphLayoutName, options: { animate: boolean; centerId?: string | null }): void;
  /** Register the node-tap handler (called with the node id, or null when the background is
   * tapped). Returns a disposer. */
  onTapNode(handler: (nodeId: string | null) => void): () => void;
  /** Visually select a node (side panel open) or clear the selection. */
  selectNode(nodeId: string | null): void;
  /** Fit the viewport to the graph. */
  fit(): void;
  /** Destroy the instance and free the canvas. */
  destroy(): void;
}

/** Creates an adapter on a container; the canvas component injects this so tests can pass a fake. */
export type GraphAdapterFactory = (container: HTMLElement) => GraphAdapter;

/** Re-exported so callers can type element arrays without importing cytoscape themselves. */
export type { cytoscape };
