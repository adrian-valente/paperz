/**
 * Pure mapping from the `GET /api/v1/graph/local` response to Cytoscape elements and back:
 * node color = primary paper type, node size = in-library citations (references — papers not
 * in the library — are mapped to a smaller diameter and flagged `reference`, so the stylesheet
 * fades them), dashed border = `needs_pdf`, edge color = first citation type (design §9.2), and
 * label highlighting: nodes whose `label_ids` do not contain the highlighted label are `dimmed`.
 * Everything here is canvas-free so vitest can test it directly; the Cytoscape instance lives
 * behind `adapter.ts` and only consumes the element definitions produced here.
 */

import type { components } from "@/api/schema";
import type cytoscape from "cytoscape";

import { edgeColor } from "@/graph/citation-type-colors";
import { paperTypeColor } from "@/graph/paper-type-colors";

export type GraphNode = components["schemas"]["GraphNode"];
export type GraphEdge = components["schemas"]["GraphEdge"];
export type LocalGraphResponse = components["schemas"]["LocalGraphResponse"];

/** Cytoscape element definition as produced by {@link toElements}. */
export type GraphElement = cytoscape.ElementDefinition;

/** Show node labels only up to this many nodes — labels are the main cost on large graphs. */
export const LABEL_NODE_THRESHOLD = 250;
/** Layout animation is disabled above this many nodes (design §9.2: usable up to ~2k nodes). */
export const ANIMATE_NODE_THRESHOLD = 500;

/** Node diameter bounds in px; size scales with sqrt(in-library citations) so hubs stand out
 * without dwarfing everything else. */
export const MIN_NODE_DIAMETER = 14;
export const MAX_NODE_DIAMETER = 56;

/** Diameter of the ego center node (at least this, so the center is unmistakable). */
export const CENTER_NODE_DIAMETER = 72;

/** The diameters as drawn (slide 06: 8–36 px at zoom 1): the stylesheet maps the data diameters
 * above (14 … the centre's 72) onto this range. The drawn size plus `DRAWN_RING` (the centre's
 * gap and accent outline, both sides) must stay below `LANE_ROW_HEIGHT` / `LANE_COLUMN_WIDTH` in
 * `lane-layout.ts` so the by-year lane layout keeps node boxes disjoint. */
export const DRAWN_MIN_DIAMETER = 8;
export const DRAWN_MAX_DIAMETER = 36;
const DRAWN_RING = 14;

/** A data diameter as drawn on the canvas, ring included (the `mapData` of `graph-style.ts`). */
export function drawnDiameter(diameter: number): number {
  const t = (Math.min(CENTER_NODE_DIAMETER, Math.max(MIN_NODE_DIAMETER, diameter)) - MIN_NODE_DIAMETER) /
    (CENTER_NODE_DIAMETER - MIN_NODE_DIAMETER);
  return DRAWN_MIN_DIAMETER + t * (DRAWN_MAX_DIAMETER - DRAWN_MIN_DIAMETER) + DRAWN_RING;
}

/** Per-type edge filter: an edge is visible when at least one of its types is not hidden, or —
 * when it has no types at all — when unclassified edges are shown. */
export interface EdgeTypeFilter {
  hiddenTypes: ReadonlySet<string>;
  showUnclassified: boolean;
}

/** All edge types visible. */
export function defaultEdgeTypeFilter(): EdgeTypeFilter {
  return { hiddenTypes: new Set(), showUnclassified: true };
}

/** Toggle one citation-type key in the filter. */
export function toggleEdgeType(filter: EdgeTypeFilter, key: string): EdgeTypeFilter {
  const hiddenTypes = new Set(filter.hiddenTypes);
  if (hiddenTypes.has(key)) hiddenTypes.delete(key);
  else hiddenTypes.add(key);
  return { ...filter, hiddenTypes };
}

/** Whether an edge passes the filter. */
export function isEdgeVisible(edge: GraphEdge, filter: EdgeTypeFilter): boolean {
  const types = edge.types ?? [];
  if (types.length === 0) return filter.showUnclassified;
  return types.some((type) => !filter.hiddenTypes.has(type));
}

/** Apply the edge filter; nodes are always kept (an isolated node is still a library paper). */
export function filterGraph(
  response: LocalGraphResponse,
  filter: EdgeTypeFilter,
): { nodes: GraphNode[]; edges: GraphEdge[] } {
  return {
    nodes: response.nodes,
    edges: response.edges.filter((edge) => isEdgeVisible(edge, filter)),
  };
}

/** Node diameter from the in-library citation count (sqrt scale, clamped). */
export function nodeDiameter(inLibraryCitations: number): number {
  const size = MIN_NODE_DIAMETER + 5 * Math.sqrt(Math.max(0, inLibraryCitations));
  return Math.min(MAX_NODE_DIAMETER, Math.max(MIN_NODE_DIAMETER, size));
}

/** Diameter of a reference node (`in_library` false): the library diameter scaled down, so a
 * reference reads as a smaller, quieter satellite of the library node with the same citations
 * (the stylesheet also fades it). */
export function referenceDiameter(inLibraryCitations: number): number {
  const size = nodeDiameter(inLibraryCitations) * 0.6;
  return Math.min(MAX_NODE_DIAMETER - 22, Math.max(MIN_NODE_DIAMETER - 6, size));
}

/** Deterministic edge id (`source->target`); the API returns one edge per citing/cited pair. */
export function edgeId(edge: Pick<GraphEdge, "source" | "target">): string {
  return `${edge.source}->${edge.target}`;
}

/** Whether a node carries the highlighted label (`GraphNode.label_ids`). */
export function isNodeHighlighted(node: GraphNode, highlightLabelId: string | null): boolean {
  return highlightLabelId != null && (node.label_ids ?? []).includes(highlightLabelId);
}

/** How many of the most-cited nodes keep a visible label (quiet labels, slide 06). */
export const PROMINENT_LABEL_COUNT = 6;

/** The short name of a paper for canvas labels: the part before ": " when it is a short
 * acronym-like head ("BERT", "GLUE", "SWAG: …" → "SWAG"), else the whole title. */
export function shortTitle(title: string | null | undefined): string {
  if (title == null || title === "") return "(untitled)";
  const colon = title.indexOf(": ");
  return colon > 0 && colon <= 24 ? title.slice(0, colon) : title;
}

/** Ids of the nodes whose label stays visible: the `count` most cited in the library (at least
 * one citation), ties broken by title for a stable choice. References never get a prominent
 * label: they are faded on the canvas. */
export function prominentNodeIds(nodes: readonly GraphNode[], count = PROMINENT_LABEL_COUNT): Set<string> {
  const ranked = nodes
    .filter((node) => node.in_library && node.in_library_citations > 0)
    .sort(
      (a, b) =>
        b.in_library_citations - a.in_library_citations || (a.title ?? "").localeCompare(b.title ?? ""),
    );
  return new Set(ranked.slice(0, count).map((node) => node.id));
}

/** Role of an edge for its weight on the canvas: in ego scope `reference` (the centre cites it),
 * `citing` (it cites the centre) or `neighbour` (between two neighbours); `library` without a
 * centre. */
type EdgeRole = "reference" | "citing" | "neighbour" | "library";

export function edgeRole(edge: Pick<GraphEdge, "source" | "target">, centerId: string | null): EdgeRole {
  if (centerId == null) return "library";
  if (edge.source === centerId) return "reference";
  if (edge.target === centerId) return "citing";
  return "neighbour";
}

/** Map graph nodes/edges to Cytoscape element definitions. Style values are carried in `data`
 * (`color`, `diameter`, `borderStyle`, `label`, `isCenter`, `dimmed`) so the adapter's
 * stylesheet stays static. `centerId` (ego scope) marks the center paper: larger node,
 * `isCenter` for the halo style, and an always-visible label even above the label threshold.
 * `highlightLabelId` dims every node that does not carry the label —
 * data-driven, so it applies identically in both layouts. */
export function toElements(
  nodes: readonly GraphNode[],
  edges: readonly GraphEdge[],
  options: { showLabels: boolean; centerId?: string | null; highlightLabelId?: string | null },
): GraphElement[] {
  const showLabels = options.showLabels && nodes.length <= LABEL_NODE_THRESHOLD;
  const centerId = options.centerId ?? null;
  const highlightLabelId = options.highlightLabelId ?? null;
  const prominent = showLabels ? prominentNodeIds(nodes.filter((node) => node.id !== centerId)) : new Set<string>();
  const nodeElements: GraphElement[] = nodes.map((node) => {
    const isCenter = node.id === centerId;
    const highlighted = isNodeHighlighted(node, highlightLabelId);
    const inLibrary = node.in_library;
    return {
      data: {
        id: node.id,
        kind: "node",
        label: showLabels || isCenter ? (node.title ?? "(untitled)") : "",
        // The canvas shows `shortLabel` for the centre, the most-cited (`prominent`),
        // the selected, hovered and keyboard-focused nodes only (the stylesheet decides).
        shortLabel: shortTitle(node.title),
        prominent: prominent.has(node.id),
        title: node.title ?? "(untitled)",
        year: node.year ?? null,
        color: paperTypeColor(node.primary_type?.key),
        // The token key the stylesheet colours by (`null`: not classified).
        typeKey: node.primary_type?.key ?? null,
        typeLabel: node.primary_type?.name ?? node.primary_type?.key ?? null,
        // Reference nodes (not in the library) are drawn smaller and faded by the stylesheet.
        diameter: isCenter
          ? Math.max(nodeDiameter(node.in_library_citations), CENTER_NODE_DIAMETER)
          : inLibrary
            ? nodeDiameter(node.in_library_citations)
            : referenceDiameter(node.in_library_citations),
        reference: !inLibrary,
        borderStyle: node.status === "needs_pdf" ? "dashed" : "solid",
        needsPdf: node.status === "needs_pdf",
        citations: node.in_library_citations,
        isCenter,
        highlighted,
        // Dimmed unless a highlight is active and the node carries the label.
        dimmed: highlightLabelId != null && !highlighted,
      },
    };
  });
  const nodeIds = new Set(nodes.map((node) => node.id));
  const edgeElements: GraphElement[] = edges
    // Defensive: drop edges whose endpoints are not in the node list (a truncated response).
    .filter((edge) => nodeIds.has(edge.source) && nodeIds.has(edge.target))
    .map((edge) => {
      const types = edge.types ?? [];
      return {
        data: {
          id: edgeId(edge),
          kind: "edge",
          source: edge.source,
          target: edge.target,
          color: edgeColor(types),
          // The token key the stylesheet colours by: the first type (`null`: unclassified).
          citeKey: types[0] ?? null,
          role: edgeRole(edge, centerId),
          types: [...types],
          unclassified: types.length === 0,
        },
      };
    });
  return [...nodeElements, ...edgeElements];
}

/** All citation-type keys present in the graph (for the filter toggles). */
export function citationTypesInGraph(edges: readonly GraphEdge[]): string[] {
  const present = new Set<string>();
  for (const edge of edges) for (const type of edge.types ?? []) present.add(type);
  return [...present];
}

/** Whether the graph has any unclassified (typeless) edge. */
export function hasUnclassifiedEdges(edges: readonly GraphEdge[]): boolean {
  return edges.some((edge) => (edge.types ?? []).length === 0);
}
