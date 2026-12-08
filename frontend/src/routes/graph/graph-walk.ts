/**
 * The keyboard walk of the graph canvas: the order in which the arrow keys visit the papers and
 * what the live region says about the focused one. Pure helpers (kept out of the component file).
 */

import type { GraphNode } from "@/graph/mapping";

/** The walk order: the centre, then by in-library citations (most first), then by title. */
export function walkOrder(nodes: readonly GraphNode[], centerId: string | null): GraphNode[] {
  return [...nodes].sort((a, b) => {
    if (a.id === centerId) return -1;
    if (b.id === centerId) return 1;
    return b.in_library_citations - a.in_library_citations || (a.title ?? "").localeCompare(b.title ?? "");
  });
}

export function nodeDescription(node: GraphNode): string {
  const parts = [node.title ?? "(untitled)"];
  if (node.year != null) parts.push(String(node.year));
  parts.push(`${node.in_library_citations} cited in library`);
  if (node.status === "needs_pdf") parts.push("needs PDF");
  return parts.join(", ");
}
