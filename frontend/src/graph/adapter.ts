/**
 * The thin adapter between the graph view and Cytoscape. The view (routes/graph) only talks to
 * this interface, so vitest can test the data mapping, filters and side panel with a fake
 * adapter and no canvas; the real implementation is `cytoscape-adapter.ts`, loaded lazily
 * (`load-adapter.ts`) so Cytoscape stays out of the initial bundle.
 */

import type cytoscape from "cytoscape";

import type { GraphPalette } from "@/graph/graph-palette";
import type { GraphElement } from "@/graph/mapping";
import type { Insets } from "@/graph/viewport";

/** Layouts offered by the layout switch (design §9.2). */
export type GraphLayoutName = "fcose" | "by-year";

export const GRAPH_LAYOUTS: readonly { name: GraphLayoutName; label: string }[] = [
  { name: "fcose", label: "Force" },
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
  /** Ring and name the keyboard-focused node, panning it into view; null clears. */
  focusNode(nodeId: string | null): void;
  /** Restyle the canvas with the colours of the current theme (no layout run). */
  setPalette(palette: GraphPalette): void;
  /** Zoom around the viewport centre (`factor` > 1 zooms in). */
  zoomBy(factor: number, options?: { animate?: boolean }): void;
  /** Fit the viewport to the graph. */
  fit(): void;
  /** What floats over the canvas (the control capsule, the selected paper's sheet), as canvas
   * edge bands: layouts, Fit and centring keep clear of it. When it changes, the `reveal` papers
   * (the selected one, then the centre) are panned into the free area if they are not in it. */
  setOcclusion(insets: Insets, options: { reveal: readonly string[]; animate: boolean }): void;
  /** Destroy the instance and free the canvas. */
  destroy(): void;
}

/** Options known when the adapter is created (the graph is loaded before the canvas mounts). */
export interface GraphAdapterOptions {
  /** The colours of the current theme. */
  palette: GraphPalette;
  /** Many nodes: pan and zoom over a static texture, edges hidden while moving. */
  large?: boolean;
}

/** Creates an adapter on a container; the canvas component injects this so tests can pass a fake. */
export type GraphAdapterFactory = (container: HTMLElement, options: GraphAdapterOptions) => GraphAdapter;

/** Re-exported so callers can type element arrays without importing cytoscape themselves. */
export type { cytoscape };
