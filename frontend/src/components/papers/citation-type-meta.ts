/**
 * Pure helpers for the citation-type chips / override popover / context hover card (design
 * §4.3, §6.5(d)); kept out of `citation-types.tsx` so that file only exports components.
 */

import { DEFAULT_CITATION_TYPES } from "@/components/papers/citation-type-colors";
import type { CitationEdge } from "@/components/papers/use-papers";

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
