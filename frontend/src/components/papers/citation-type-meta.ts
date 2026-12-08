/**
 * Pure helpers for the citation-type chips / override popover / context hover card (design
 * §4.3, §6.5(d)); kept out of `citation-types.tsx` so that file only exports components.
 */

import {
  citationTypeColor,
  citationTypeLabel,
  DEFAULT_CITATION_TYPES,
} from "@/components/papers/citation-type-colors";
import type { CitationEdge } from "@/components/papers/use-papers";

/** The theme token of each default citation type (`--color-cite-<token>`, light and dark). */
const CITATION_TYPE_TOKENS: Record<string, string> = {
  uses_data: "uses-data",
  uses_method: "uses-method",
  builds_on: "builds-on",
  compares_against: "compares",
  supports: "supports",
  contradicts: "contradicts",
  background: "background",
};

/** The short words of the deck's chips and segments ("Compares", not "Compares against"). */
const CITATION_TYPE_SHORT: Record<string, string> = {
  uses_data: "Uses data",
  uses_method: "Uses method",
  builds_on: "Builds on",
  compares_against: "Compares",
  supports: "Supports",
  contradicts: "Contradicts",
  background: "Background",
};

/** A CSS colour for a citation type: its theme token, or the shared palette for custom keys. */
export function citationTypeTokenColor(key: string): string {
  const token = CITATION_TYPE_TOKENS[key];
  return token === undefined ? citationTypeColor(key) : `var(--color-cite-${token})`;
}

/** The short chip word of a citation type. */
export function shortCitationTypeLabel(key: string): string {
  return CITATION_TYPE_SHORT[key] ?? citationTypeLabel(key);
}

/** Orders citation-type keys: the defaults in design order, then custom keys alphabetically. */
export function compareCitationTypes(a: string, b: string): number {
  const ia = DEFAULT_CITATION_TYPES.indexOf(a);
  const ib = DEFAULT_CITATION_TYPES.indexOf(b);
  if (ia !== -1 || ib !== -1) return (ia === -1 ? Infinity : ia) - (ib === -1 ? Infinity : ib);
  return a.localeCompare(b);
}

/** The number of in-text contexts of an edge (detailed ones, else the plain sentences). */
export function contextCount(edge: CitationEdge): number {
  return Math.max(edge.context_details?.length ?? 0, edge.contexts?.length ?? 0);
}

/** Display labels for the `SectionKind` values of a citation context. */
export const SECTION_KIND_LABELS: Record<string, string> = {
  abstract: "Abstract",
  intro: "Introduction",
  methods: "Methods",
  results: "Results",
  discussion: "Discussion",
  conclusion: "Conclusion",
  data_availability: "Data availability",
  code_availability: "Code availability",
  other: "Other section",
};

export function sectionKindLabel(kind: string | null | undefined): string {
  if (kind == null) return "unknown section";
  return SECTION_KIND_LABELS[kind] ?? kind;
}

/** The citation-type keys offered by the override popover: defaults plus keys on this edge. */
export function citationTypeOptions(edge: CitationEdge): string[] {
  const keys = new Set<string>(DEFAULT_CITATION_TYPES);
  for (const assignment of [...(edge.types ?? []), ...(edge.llm_suggestion ?? [])]) {
    keys.add(assignment.key);
  }
  return [...keys];
}
