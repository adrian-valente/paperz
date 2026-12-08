/**
 * Local citation graph (`/graph`, design §9.2; A9, slide 06). `/graph?center=<paperId>&hops=1|2`
 * shows the paper's ego graph; `/graph` alone shows the whole library (when small).
 *
 * A full-bleed canvas (the shell's full-bleed layout: no padding, the window's height, no page
 * scroll) with one floating control capsule (scope and hops, layout, highlight label,
 * legend = edge filters), a zoom stack and the counts in the bottom-left corner, and the selected
 * paper in a floating sheet on the right (a bottom sheet under 900 px).
 *
 * Nodes are colored by primary paper type, sized by in-library citations and dashed when
 * `needs_pdf`; edges are colored by citation type with per-type filter switches; layouts are
 * fcose and "by year" (a non-overlapping lane layout, one column per year, see
 * `src/graph/lane-layout.ts`). Colours come from the theme tokens and follow the theme without a
 * new layout. In ego mode the center paper is unmistakable (larger node with an accent halo and
 * the only serif label) and the initial viewport centers on it. Sprint 3 (T36): "Highlight"
 * (pool → label) dims every node that does not carry the label, in both layouts. The Cytoscape
 * instance lives behind `src/graph/adapter.ts` (loaded lazily) so the mapping and filters are
 * unit-testable without a canvas.
 */

import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { useSearch } from "@tanstack/react-router";

import { GraphCanvas } from "@/routes/graph/graph-canvas";
import { GraphControls } from "@/routes/graph/graph-controls";
import { GraphSidePanel } from "@/routes/graph/graph-side-panel";
import { centerRelation } from "@/routes/graph/use-center-relation";
import { walkOrder } from "@/routes/graph/graph-walk";
import { SkeletonBlock } from "@/components/primitives/skeletons";
import { rememberPaperList, useCurrentHref } from "@/components/papers/paper-list-context";
import { apiErrorMessage } from "@/components/papers/use-papers";
import { Button } from "@/components/ui/button";
import type { GraphLayoutName } from "@/graph/adapter";
import { loadCytoscapeAdapter } from "@/graph/load-adapter";
import {
  ANIMATE_NODE_THRESHOLD,
  defaultEdgeTypeFilter,
  filterGraph,
  toElements,
  type EdgeTypeFilter,
  type GraphEdge,
} from "@/graph/mapping";
import { useLocalGraph, type LocalGraphParams } from "@/graph/use-graph-data";
import { useReducedMotion } from "@/lib/motion";

// A cold start on /graph (a deep link, a reload) fetches the Cytoscape chunk alongside the app
// instead of after the page mounts. Every other page leaves it alone.
if (typeof window !== "undefined" && window.location.pathname === "/graph") {
  void loadCytoscapeAdapter().catch(() => undefined);
}

/** Above this many nodes the canvas pans over a static texture. */
const LARGE_GRAPH_NODES = 400;

function GraphStats({
  nodes,
  edges,
  centerId,
  hops,
}: {
  nodes: number;
  edges: readonly GraphEdge[];
  centerId: string | null;
  hops: 1 | 2;
}) {
  const references = centerId == null ? 0 : edges.filter((edge) => edge.source === centerId).length;
  const citedBy = centerId == null ? 0 : edges.filter((edge) => edge.target === centerId).length;
  return (
    <p data-testid="graph-stats" className="pb-1 text-xs text-ink-2 tabular-nums">
      {nodes} nodes, {edges.length} edges
      {centerId != null ? (
        <>
          {" "}
          · {hops} hop{hops > 1 ? "s" : ""} · {references} {references === 1 ? "reference" : "references"}, {citedBy} cited by
        </>
      ) : (
        " · whole library"
      )}
    </p>
  );
}

function GraphLoading() {
  return (
    <div role="status" aria-label="Loading the graph" className="absolute inset-0 grid place-items-center">
      <div className="relative size-48">
        <SkeletonBlock className="absolute top-1/2 left-1/2 size-14 -translate-x-1/2 -translate-y-1/2 rounded-full" />
        <SkeletonBlock className="absolute top-3 left-8 size-5 rounded-full" />
        <SkeletonBlock className="absolute top-10 right-4 size-7 rounded-full" />
        <SkeletonBlock className="absolute bottom-6 left-3 size-6 rounded-full" />
        <SkeletonBlock className="absolute right-10 bottom-2 size-4 rounded-full" />
      </div>
    </div>
  );
}

function CanvasNotice({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="absolute inset-0 grid place-items-center p-6">
      <div className="flex max-w-sm flex-col items-center gap-2 rounded-xl bg-surface px-6 py-5 text-center shadow-md">
        <p className="text-base font-semibold text-ink">{title}</p>
        {children}
      </div>
    </div>
  );
}

export function GraphPage() {
  const search = useSearch({ from: "/graph" });
  const center = search.center;
  const hops = search.hops ?? 1;
  const href = useCurrentHref();
  const reducedMotion = useReducedMotion();

  // Fetch the Cytoscape chunk while the graph loads.
  useEffect(() => {
    void loadCytoscapeAdapter().catch(() => undefined);
  }, []);

  const params = useMemo<LocalGraphParams>(
    () => (center != null ? { scope: "ego", center, hops } : { scope: "library", hops }),
    [center, hops],
  );
  const query = useLocalGraph(params);

  const [layout, setLayout] = useState<GraphLayoutName>("fcose");
  const [filter, setFilter] = useState<EdgeTypeFilter>(defaultEdgeTypeFilter());
  // Sprint 3 (T36): the highlighted label (pool → label in the controls); nodes carrying it keep
  // full opacity, the others are dimmed (in both layouts — it is element data, not layout state).
  const [highlight, setHighlight] = useState<{ poolId: string; labelId: string | null }>({
    poolId: "all",
    labelId: null,
  });
  // Selection is keyed by the graph params: switching center/hops loads a different graph, so the
  // old selection is simply not carried over (no effect needed).
  const [selection, setSelection] = useState<{ params: LocalGraphParams; id: string } | null>(null);
  const selectedId = selection != null && selection.params === params ? selection.id : null;
  const selectNode = (nodeId: string | null) =>
    setSelection(nodeId != null ? { params, id: nodeId } : null);

  const filtered = useMemo(
    () => (query.data != null ? filterGraph(query.data, filter) : null),
    [query.data, filter],
  );
  const elements = useMemo(
    () =>
      filtered != null
        ? toElements(filtered.nodes, filtered.edges, {
            showLabels: true,
            centerId: center ?? null,
            highlightLabelId: highlight.labelId,
          })
        : [],
    [filtered, center, highlight.labelId],
  );
  const nodeCount = filtered?.nodes.length ?? 0;
  const animate = nodeCount <= ANIMATE_NODE_THRESHOLD && !reducedMotion;
  const selectedNode = filtered?.nodes.find((node) => node.id === selectedId) ?? null;
  const centerNode = center != null ? (query.data?.nodes.find((node) => node.id === center) ?? null) : null;
  const allEdges = query.data?.edges ?? [];
  const shownNodes = filtered?.nodes;

  // What floats over the canvas: fits and centring keep the papers clear of the capsule and of the
  // selected paper's sheet.
  const [capsule, setCapsule] = useState<HTMLDivElement | null>(null);
  const [sheet, setSheet] = useState<HTMLElement | null>(null);
  const sheetOpen = selectedNode != null;
  const covers = useMemo(() => [capsule, sheetOpen ? sheet : null], [capsule, sheet, sheetOpen]);

  // Opening a paper from the sheet records the graph's papers (in the keyboard walk's order: the
  // centre, then the most cited) for the paper page's J / K and its ‹ Graph back link.
  const rememberGraphList = useCallback(() => {
    rememberPaperList({
      ids: walkOrder(shownNodes ?? [], center ?? null).map((node) => node.id),
      label: "Graph",
      href,
    });
  }, [shownNodes, center, href]);

  return (
    <section
      aria-labelledby="graph-heading"
      className="@container relative isolate min-h-0 flex-1 overflow-hidden bg-bg"
    >
      <h1 id="graph-heading" className="sr-only">
        Graph
      </h1>

      <div
        ref={setCapsule}
        className="absolute top-4 left-4 z-10 flex max-w-[calc(100%-2rem)] flex-col items-start gap-2"
      >
        <GraphControls
          center={center}
          centerNode={centerNode}
          onSelectCenter={() => center != null && selectNode(center)}
          hops={hops}
          layout={layout}
          onLayoutChange={setLayout}
          filter={filter}
          onFilterChange={setFilter}
          edges={allEdges}
          highlightPoolId={highlight.poolId}
          highlightLabelId={highlight.labelId}
          onHighlightPoolChange={(poolId) => setHighlight({ poolId, labelId: null })}
          onHighlightLabelChange={(labelId) => setHighlight((current) => ({ ...current, labelId }))}
          className="max-w-full"
        />
        {query.data?.truncated && (
          <p role="status" className="rounded-full bg-surface px-3 py-1 text-xs text-ink-2 shadow-sm">
            <span className="font-[560] text-ink">Graph truncated:</span> showing at most {query.data.node_cap}{" "}
            nodes; center on a paper for a smaller ego graph.
          </p>
        )}
      </div>

      {query.isPending ? (
        <GraphLoading />
      ) : query.isError ? (
        <CanvasNotice title="Could not load the graph">
          <p className="text-sm text-ink-2">{apiErrorMessage(query.error)}</p>
          <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
            Retry
          </Button>
        </CanvasNotice>
      ) : (
        <>
          <GraphCanvas
            elements={elements}
            nodes={filtered?.nodes ?? []}
            layout={layout}
            animate={animate}
            selectedId={selectedId}
            centerId={center ?? null}
            onSelectNode={selectNode}
            large={nodeCount > LARGE_GRAPH_NODES}
            covers={covers}
            footer={
              filtered != null && (
                <GraphStats nodes={nodeCount} edges={filtered.edges} centerId={center ?? null} hops={hops} />
              )
            }
          />
          {query.data.nodes.length === 0 && (
            <CanvasNotice title="No papers in this graph yet.">
              <p className="text-sm text-ink-2">Papers appear here once they are in the library.</p>
            </CanvasNotice>
          )}
        </>
      )}

      {selectedNode != null && (
        <GraphSidePanel
          node={selectedNode}
          centerId={center ?? null}
          centerTitle={centerNode?.title ?? null}
          relation={centerRelation(allEdges, center ?? null, selectedNode.id)}
          onClose={() => selectNode(null)}
          onOpenPaper={rememberGraphList}
          onSheetElement={setSheet}
        />
      )}
    </section>
  );
}
