/**
 * Edge colors of the local graph view: one color per default citation type (design §6.5 table,
 * keys as seeded into `citation_types`). An edge's color is the color of its first type; edges
 * with no classification yet are gray.
 *
 * Colors come from the shared palette in `components/papers/citation-type-colors.ts`, so an edge
 * and the paper page's citation-type chip use the same color. Unknown keys fall back to
 * {@link UNKNOWN_CITATION_TYPE_COLOR}.
 */

import { citationTypeColor as sharedCitationTypeColor } from "@/components/papers/citation-type-colors";

export interface CitationTypeStyle {
  /** Taxonomy key (`citation_types.key`). */
  key: string;
  /** Human-readable label: the default taxonomy's names (design §6.5). */
  label: string;
  /** Edge color. */
  color: string;
}

/** The seven default citation types (design §6.5) with their edge colors. */
export const DEFAULT_CITATION_TYPES: readonly CitationTypeStyle[] = [
  { key: "uses_data", label: "Uses data / resource", color: sharedCitationTypeColor("uses_data") },
  { key: "uses_method", label: "Uses method / tool", color: sharedCitationTypeColor("uses_method") },
  { key: "builds_on", label: "Builds on", color: sharedCitationTypeColor("builds_on") },
  { key: "compares_against", label: "Compares against", color: sharedCitationTypeColor("compares_against") },
  { key: "supports", label: "Supports", color: sharedCitationTypeColor("supports") },
  { key: "contradicts", label: "Contradicts", color: sharedCitationTypeColor("contradicts") },
  { key: "background", label: "Background", color: sharedCitationTypeColor("background") },
];

/** Color for edges whose `types` is empty (not classified yet). */
export const UNCLASSIFIED_EDGE_COLOR = "#d1d5db";

/** Color for an edge whose types are all unknown keys. */
export const UNKNOWN_CITATION_TYPE_COLOR = "#6b7280";

const BY_KEY = new Map(DEFAULT_CITATION_TYPES.map((type) => [type.key, type]));

/** Edge color for a single citation-type key. */
export function citationTypeColor(key: string): string {
  return BY_KEY.get(key)?.color ?? UNKNOWN_CITATION_TYPE_COLOR;
}

/** Edge color for an edge: its first type's color, or the unclassified gray when empty. */
export function edgeColor(types: readonly string[]): string {
  const first = types[0];
  return first != null ? citationTypeColor(first) : UNCLASSIFIED_EDGE_COLOR;
}

/** Display label for a citation-type key. */
export function citationTypeLabel(key: string): string {
  return BY_KEY.get(key)?.label ?? key;
}
