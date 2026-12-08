/**
 * The "by year" **lane layout** (design §9.2, user feedback: the old dagre-snapped layout
 * superposed nodes within a year). One column per publication year, chronological left to right,
 * papers without a year in a trailing "unknown" column; nodes inside a column occupy separate
 * lanes (rows) so node boxes never overlap; edges run between columns. Columns are centred
 * vertically (so edges from a lone paper to a busy year fan out instead of running along one
 * line) under one row of year headers above the tallest column, the timeline's axis. The grid is
 * as tight as the drawn nodes allow, so a whole ego timeline fits the window at a readable zoom.
 *
 * Like git-graph/commit-graph tools: within each column the lane order is chosen by a few barycenter
 * sweeps over the neighboring columns (minimizing edge crossings), with the ego center pinned to
 * the top lane of its column so its lane stays prominent. Everything is a pure function of the
 * element list — no canvas — so vitest can assert the no-overlap, ordering and determinism
 * properties directly; `cytoscape-adapter.ts` feeds the result to Cytoscape's `preset` layout.
 *
 * Sizing invariant: `LANE_COLUMN_WIDTH` and `LANE_ROW_HEIGHT` both exceed the largest node as
 * drawn, ring included (the ego center: `drawnDiameter(CENTER_NODE_DIAMETER)` in `mapping.ts`),
 * which is what guarantees that no two node boxes intersect.
 */

import { drawnDiameter, type GraphElement } from "@/graph/mapping";

/** Width of one year column in px (> any drawn node). */
export const LANE_COLUMN_WIDTH = 120;
/** Vertical distance between two lanes of one column in px (> any drawn node). */
export const LANE_ROW_HEIGHT = 52;
/** Label of the trailing column for papers without a publication year. */
export const UNKNOWN_YEAR_LABEL = "unknown";
/** Number of down+up barycenter sweeps over the columns (edge-crossing reduction). */
export const LANE_CROSSING_ITERATIONS = 4;

/** A node as the layout sees it: identity, year column and drawn diameter (ring included). */
export interface LaneNode {
  id: string;
  year: number | null;
  diameter: number;
}

/** An edge as the layout sees it (only used for the barycenter ordering). */
export interface LaneEdge {
  source: string;
  target: string;
}

export interface LanePosition {
  x: number;
  y: number;
}

/** Column key: the publication year, or `"unknown"` for the trailing column. */
export type LaneColumnKey = number | "unknown";

export interface LaneColumn {
  key: LaneColumnKey;
  /** Column header text: the year, or "unknown". */
  label: string;
  /** Column x (left edge of the column's nodes). */
  x: number;
  /** Node ids, top lane first. */
  nodeIds: string[];
}

/** A column-header element (year axis): one row for all, a lane above the tallest column. */
export interface LaneHeader {
  id: string;
  label: string;
  position: LanePosition;
}

export interface LaneLayout {
  /** Node id → position (the `preset` layout input). */
  positions: Map<string, LanePosition>;
  columns: LaneColumn[];
  headers: LaneHeader[];
  /** Bounding box of node positions (for tests/debugging). */
  width: number;
  height: number;
}

export interface LaneLayoutOptions {
  /** Ego center paper id: pinned to the top lane of its column. */
  centerId?: string | null;
  columnWidth?: number;
  rowHeight?: number;
  iterations?: number;
}

function columnKey(year: number | null): LaneColumnKey {
  return year != null ? year : "unknown";
}

/**
 * Compute the lane layout for `nodes`/`edges`. Deterministic: equal inputs give equal outputs
 * (all sorts are total orders with an id tie-break). Runs in O(iterations · (n + m)), fine for
 * ~2k nodes.
 */
export function computeLaneLayout(
  nodes: readonly LaneNode[],
  edges: readonly LaneEdge[],
  options: LaneLayoutOptions = {},
): LaneLayout {
  const columnWidth = options.columnWidth ?? LANE_COLUMN_WIDTH;
  const rowHeight = options.rowHeight ?? LANE_ROW_HEIGHT;
  const iterations = options.iterations ?? LANE_CROSSING_ITERATIONS;
  const centerId = options.centerId ?? null;

  // Group into columns: known years sorted ascending, "unknown" last.
  const byKey = new Map<LaneColumnKey, LaneNode[]>();
  for (const node of nodes) {
    const key = columnKey(node.year);
    const list = byKey.get(key);
    if (list != null) list.push(node);
    else byKey.set(key, [node]);
  }
  const keys = [...byKey.keys()].sort((a, b) =>
    a === "unknown" ? 1 : b === "unknown" ? -1 : (a as number) - (b as number),
  );
  const columns: LaneNode[][] = keys.map((key) => byKey.get(key)!);

  // Adjacency (only edges whose endpoints are both present).
  const nodeIds = new Set(nodes.map((n) => n.id));
  const neighbors = new Map<string, Set<string>>();
  for (const node of nodes) neighbors.set(node.id, new Set());
  for (const edge of edges) {
    if (!nodeIds.has(edge.source) || !nodeIds.has(edge.target)) continue;
    neighbors.get(edge.source)!.add(edge.target);
    neighbors.get(edge.target)!.add(edge.source);
  }
  const degree = (id: string) => neighbors.get(id)?.size ?? 0;

  // Initial lane order per column: center first (prominent lane), then higher degree, then id.
  const isCenter = (id: string) => id === centerId;
  const initialOrder = (a: LaneNode, b: LaneNode) =>
    Number(isCenter(b.id)) - Number(isCenter(a.id)) || degree(b.id) - degree(a.id) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
  for (const column of columns) column.sort(initialOrder);

  // lane index of every node within its column
  const laneOf = new Map<string, number>();
  const indexLanes = () => {
    laneOf.clear();
    for (const column of columns) column.forEach((node, lane) => laneOf.set(node.id, lane));
  };
  indexLanes();

  // Barycenter sweeps: reorder each column by the mean lane of its neighbors in the adjacent
  // column (nodes without such neighbors keep their lane). Down (left→right), then up.
  const reorder = (columnIndex: number, referenceIndex: number) => {
    const column = columns[columnIndex]!;
    const referenceLanes = new Map(columns[referenceIndex]!.map((node, lane) => [node.id, lane]));
    const scored = column.map((node, lane) => {
      const refs = [...(neighbors.get(node.id) ?? [])].filter((id) => referenceLanes.has(id));
      const barycenter =
        refs.length > 0 ? refs.reduce((sum, id) => sum + referenceLanes.get(id)!, 0) / refs.length : lane;
      return { node, barycenter, lane };
    });
    scored.sort(
      (a, b) =>
        Number(isCenter(b.node.id)) - Number(isCenter(a.node.id)) ||
        a.barycenter - b.barycenter ||
        a.lane - b.lane ||
        (a.node.id < b.node.id ? -1 : a.node.id > b.node.id ? 1 : 0),
    );
    columns[columnIndex] = scored.map((entry) => entry.node);
    indexLanes();
  };
  for (let iteration = 0; iteration < iterations; iteration++) {
    for (let c = 1; c < columns.length; c++) reorder(c, c - 1);
    for (let c = columns.length - 2; c >= 0; c--) reorder(c, c + 1);
  }

  // Positions: x = column, y = lane, each column vertically centered on y = 0; the headers in one
  // row, a lane above the top of the tallest column.
  const positions = new Map<string, LanePosition>();
  const columnOut: LaneColumn[] = [];
  const headers: LaneHeader[] = [];
  let height = 0;
  const tallest = Math.max(0, ...columns.map((column) => column.length));
  const headerY = (-(tallest - 1) / 2) * rowHeight - rowHeight;
  columns.forEach((column, columnIndex) => {
    const x = columnIndex * columnWidth;
    const top = (-(column.length - 1) / 2) * rowHeight;
    height = Math.max(height, column.length * rowHeight);
    column.forEach((node, lane) => {
      positions.set(node.id, { x, y: top + lane * rowHeight });
    });
    const key = keys[columnIndex]!;
    columnOut.push({ key, label: key === "unknown" ? UNKNOWN_YEAR_LABEL : String(key), x, nodeIds: column.map((n) => n.id) });
    headers.push({
      id: `year-header-${String(key)}`,
      label: key === "unknown" ? UNKNOWN_YEAR_LABEL : String(key),
      position: { x, y: headerY },
    });
  });

  return {
    positions,
    columns: columnOut,
    headers,
    width: Math.max(0, (columns.length - 1) * columnWidth),
    height,
  };
}

/** The lane layout as a `preset` layout input: id → position map plus the column headers. */
export interface LaneLayoutPlan {
  positions: Record<string, LanePosition>;
  columns: LaneColumn[];
  headers: LaneHeader[];
}

/**
 * Plan the by-year layout over Cytoscape element definitions (as produced by `toElements`):
 * node positions for the `preset` layout and the year-header elements to add on top. Pure — the
 * adapter just feeds the result to Cytoscape.
 */
export function planLaneLayout(
  elements: readonly GraphElement[],
  options: LaneLayoutOptions = {},
): LaneLayoutPlan {
  const nodes: LaneNode[] = [];
  const edges: LaneEdge[] = [];
  for (const element of elements) {
    const data = element.data as { kind?: string; id?: string; year?: number | null; diameter?: number; source?: string; target?: string };
    if (data.kind === "node" && typeof data.id === "string") {
      nodes.push({ id: data.id, year: data.year ?? null, diameter: drawnDiameter(data.diameter ?? 0) });
    } else if (data.kind === "edge" && typeof data.source === "string" && typeof data.target === "string") {
      edges.push({ source: data.source, target: data.target });
    }
  }
  const layout = computeLaneLayout(nodes, edges, options);
  const positions: Record<string, LanePosition> = {};
  for (const [id, position] of layout.positions) positions[id] = position;
  return { positions, columns: layout.columns, headers: layout.headers };
}

/** The Cytoscape element definition for a year column header (non-interactive axis label). */
export function laneHeaderElement(header: LaneHeader): GraphElement {
  return {
    data: { id: header.id, kind: "year-header", label: header.label },
    position: { ...header.position },
    selectable: false,
    grabbable: false,
    classes: "year-header",
  };
}
