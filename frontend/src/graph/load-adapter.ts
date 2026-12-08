/**
 * Lazy loading of the Cytoscape adapter: `cytoscape-adapter.ts` (Cytoscape and fcose, the bulk
 * of the graph's code) is a separate chunk fetched the first time a graph is shown, so the
 * initial bundle of every other page stays free of it. The graph page starts the load as soon as
 * it mounts, in parallel with the graph request; links to the graph (the sidebar's Graph,
 * `OpenGraphLink`) start it on hover or focus. One promise per session.
 */

import type { GraphAdapterFactory } from "@/graph/adapter";

let pending: Promise<GraphAdapterFactory> | null = null;

/** The Cytoscape adapter factory, loaded once. A failed load is retried on the next call. */
export function loadCytoscapeAdapter(): Promise<GraphAdapterFactory> {
  pending ??= import("@/graph/cytoscape-adapter").then(
    (module) => module.createCytoscapeAdapter,
    (error: unknown) => {
      pending = null;
      throw error;
    },
  );
  return pending;
}

/** Starts loading the adapter ahead of a likely visit to the graph (hover or focus of a link). */
export function preloadCytoscapeAdapter(): void {
  void loadCytoscapeAdapter().catch(() => undefined);
}
