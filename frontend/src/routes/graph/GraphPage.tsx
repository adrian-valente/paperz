/**
 * Local citation graph (`/graph`, design §9.2, sprint-2 objective 9). `/graph?center=<paperId>&
 * hops=1|2` shows the paper's ego graph; `/graph` alone shows the whole library (when small).
 *
 * Nodes are colored by primary paper type, sized by in-library citations and dashed when
 * `needs_pdf`; edges are colored by citation type with per-type filter toggles; layouts are fcose
 * and "by year" (a non-overlapping lane layout, one column per year, see `src/graph/lane-layout.ts`).
 * In ego mode the center paper is unmistakable (larger node with a thick outline and an
 * always-visible label) and the initial viewport centers on it; tapping a node opens the side
 * panel with the paper's authors and tldr. Sprint 3 (T36): the controls' "Highlight label"
 * (pool → label) dims every node that does not carry the label, in both layouts. The
 * Cytoscape instance lives behind `src/graph/adapter.ts` so the mapping and filters are
 * unit-testable without a canvas.
 */

import { useMemo, useState } from "react";
import { useSearch } from "@tanstack/react-router";

import { GraphCanvas } from "@/routes/graph/graph-canvas";
import { GraphControls } from "@/routes/graph/graph-controls";
import { GraphSidePanel } from "@/routes/graph/graph-side-panel";
import { apiErrorMessage } from "@/components/papers/use-papers";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Skeleton } from "@/components/ui/skeleton";
import type { GraphLayoutName } from "@/graph/adapter";
import {
  ANIMATE_NODE_THRESHOLD,
  defaultEdgeTypeFilter,
  filterGraph,
  toElements,
  type EdgeTypeFilter,
} from "@/graph/mapping";
import { useLocalGraph, type LocalGraphParams } from "@/graph/use-graph-data";

export function GraphPage() {
  const search = useSearch({ from: "/graph" });
  const center = search.center;
  const hops = search.hops ?? 1;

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
  const animate = (filtered?.nodes.length ?? 0) <= ANIMATE_NODE_THRESHOLD;
  const selectedNode = filtered?.nodes.find((node) => node.id === selectedId) ?? null;

  return (
    <section className="flex h-[calc(100vh-9rem)] flex-col gap-3">
      <header className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold">Graph</h1>
          <p className="text-sm text-muted-foreground">
            {center != null
              ? "The citation neighborhood of this paper."
              : "Your whole library as a citation graph."}
          </p>
        </div>
        {query.data != null && (
          <span className="text-sm text-muted-foreground">
            {filtered?.nodes.length ?? 0} nodes, {filtered?.edges.length ?? 0} edges
          </span>
        )}
      </header>

      <GraphControls
        center={center}
        hops={hops}
        layout={layout}
        onLayoutChange={setLayout}
        filter={filter}
        onFilterChange={setFilter}
        edges={filtered?.edges ?? []}
        highlightPoolId={highlight.poolId}
        highlightLabelId={highlight.labelId}
        onHighlightPoolChange={(poolId) => setHighlight({ poolId, labelId: null })}
        onHighlightLabelChange={(labelId) => setHighlight((current) => ({ ...current, labelId }))}
      />

      {query.isError && (
        <Alert variant="destructive">
          <AlertTitle>Could not load the graph</AlertTitle>
          <AlertDescription>{apiErrorMessage(query.error)}</AlertDescription>
        </Alert>
      )}
      {query.data?.truncated && (
        <Alert>
          <AlertTitle>Graph truncated</AlertTitle>
          <AlertDescription>
            Showing at most {query.data.node_cap} nodes; center on a paper for a smaller ego graph.
          </AlertDescription>
        </Alert>
      )}

      {query.isPending ? (
        <Skeleton className="min-h-0 flex-1" />
      ) : (
        <div className="flex min-h-0 flex-1 gap-3">
          <GraphCanvas
            elements={elements}
            layout={layout}
            animate={animate}
            selectedId={selectedId}
            centerId={center ?? null}
            onSelectNode={selectNode}
          />
          {selectedNode != null && (
            <GraphSidePanel node={selectedNode} onClose={() => selectNode(null)} />
          )}
        </div>
      )}
      {query.data != null && query.data.nodes.length === 0 && (
        <p className="text-sm text-muted-foreground">No papers in this graph yet.</p>
      )}
    </section>
  );
}
