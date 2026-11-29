/**
 * The graph canvas: owns the {@link GraphAdapter} lifecycle. The Cytoscape instance stays behind
 * the adapter so tests can inject a fake (`adapterFactory`) and never render a real canvas; the
 * default factory is `createCytoscapeAdapter`.
 *
 * Updates are batched through the adapter: new elements replace the old ones and the layout runs
 * in the same effect, with animation disabled above `ANIMATE_NODE_THRESHOLD` nodes.
 */

import { useEffect, useRef } from "react";

import type { GraphAdapter, GraphAdapterFactory, GraphLayoutName } from "@/graph/adapter";
import { createCytoscapeAdapter } from "@/graph/cytoscape-adapter";
import type { GraphElement } from "@/graph/mapping";
import { cn } from "@/lib/utils";

export function GraphCanvas({
  elements,
  layout,
  animate,
  selectedId,
  centerId,
  onSelectNode,
  adapterFactory = createCytoscapeAdapter,
  className,
}: {
  elements: readonly GraphElement[];
  layout: GraphLayoutName;
  animate: boolean;
  selectedId: string | null;
  /** Ego center paper id: the layout centers the initial viewport on it. */
  centerId?: string | null;
  onSelectNode: (nodeId: string | null) => void;
  /** Injectable so tests can pass a fake adapter instead of rendering a canvas. */
  adapterFactory?: GraphAdapterFactory;
  className?: string;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const adapterRef = useRef<GraphAdapter | null>(null);
  const handlerRef = useRef(onSelectNode);

  useEffect(() => {
    handlerRef.current = onSelectNode;
  }, [onSelectNode]);

  useEffect(() => {
    const container = containerRef.current;
    if (container == null) return;
    const adapter = adapterFactory(container);
    adapterRef.current = adapter;
    const dispose = adapter.onTapNode((nodeId) => handlerRef.current(nodeId));
    return () => {
      dispose();
      adapter.destroy();
      adapterRef.current = null;
    };
  }, [adapterFactory]);

  useEffect(() => {
    const adapter = adapterRef.current;
    if (adapter == null) return;
    adapter.setElements(elements);
    adapter.runLayout(layout, { animate, centerId: centerId ?? null });
  }, [elements, layout, animate, centerId]);

  useEffect(() => {
    adapterRef.current?.selectNode(selectedId);
  }, [selectedId]);

  return (
    <div
      ref={containerRef}
      data-testid="graph-canvas"
      className={cn("min-h-0 flex-1 rounded-md border bg-background", className)}
    />
  );
}
