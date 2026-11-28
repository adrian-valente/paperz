/**
 * Citation-type color palette (design §6.5(d), §9.2). One stable color per citation-type
 * `key`, used by the paper page's citation-type chips and by the graph view (T24) for edge
 * colors, so both render the same type in the same color.
 *
 * Keys are open-ended (admins can add citation types), so unknown keys get a deterministic
 * fallback color derived from the key's hash — never a random or missing color.
 */

/** The default citation types of design §6.5(d), in display order. */
export const DEFAULT_CITATION_TYPES: readonly string[] = [
  "uses_data",
  "uses_method",
  "builds_on",
  "compares_against",
  "supports",
  "contradicts",
  "background",
] as const;

/** Color per default citation-type key (hex, usable both as CSS color and in Cytoscape styles). */
export const CITATION_TYPE_COLORS: Record<string, string> = {
  uses_data: "#0ea5e9",
  uses_method: "#8b5cf6",
  builds_on: "#f59e0b",
  compares_against: "#f97316",
  supports: "#22c55e",
  contradicts: "#ef4444",
  background: "#64748b",
};

/** Deterministic fallback color for a citation-type key outside the default set. */
export function fallbackTypeColor(key: string): string {
  let hash = 0;
  for (let index = 0; index < key.length; index += 1) {
    hash = (hash * 31 + key.charCodeAt(index)) % 360;
  }
  return `hsl(${hash} 65% 45%)`;
}

/** The color of a citation-type key: the palette entry, or the deterministic fallback. */
export function citationTypeColor(key: string): string {
  return CITATION_TYPE_COLORS[key] ?? fallbackTypeColor(key);
}

/** "uses_method" → "Uses method" (display label when the API does not carry a name). */
export function citationTypeLabel(key: string): string {
  const words = key.split("_");
  return words
    .map((part, index) => (index === 0 ? part.charAt(0).toUpperCase() + part.slice(1) : part))
    .join(" ");
}
