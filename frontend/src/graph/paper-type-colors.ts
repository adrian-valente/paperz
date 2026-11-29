/**
 * Node colors of the local graph view: one color per default paper type (design §6.5 table,
 * keys as seeded into `paper_types`). A node without a classification (not analyzed yet) falls
 * back to a neutral gray.
 *
 * T24 owns this palette (`frontend/src/graph/`); if the taxonomy is extended in the admin UI,
 * unknown keys fall back to {@link UNKNOWN_PAPER_TYPE_COLOR} until a color is assigned here.
 */

import { paperTypeColor as sharedPaperTypeColor } from "@/components/papers/paper-type-colors";

export interface PaperTypeStyle {
  /** Taxonomy key (`paper_types.key`). */
  key: string;
  /** Human-readable label (design §6.5). */
  label: string;
  /** Node fill/border color. */
  color: string;
}

/** The default paper types (design §6.5, plus `experiment`) with their graph colors. */
export const DEFAULT_PAPER_TYPES: readonly PaperTypeStyle[] = [
  { key: "observation", label: "Observation / new data", color: sharedPaperTypeColor("observation") },
  { key: "experiment", label: "Experiment", color: sharedPaperTypeColor("experiment") },
  { key: "method", label: "Method / tool / algorithm", color: sharedPaperTypeColor("method") },
  { key: "theory", label: "Theoretical framework / model", color: sharedPaperTypeColor("theory") },
  { key: "proof", label: "Proof / formal result", color: sharedPaperTypeColor("proof") },
  { key: "review", label: "Review / survey", color: sharedPaperTypeColor("review") },
  { key: "opinion", label: "Opinion / perspective", color: sharedPaperTypeColor("opinion") },
];

/** Color for nodes whose `primary_type` is null or not in {@link DEFAULT_PAPER_TYPES}. */
export const UNKNOWN_PAPER_TYPE_COLOR = "#9ca3af";

const BY_KEY = new Map(DEFAULT_PAPER_TYPES.map((type) => [type.key, type]));

/** Node color for a paper-type key (gray when unknown or unset). */
export function paperTypeColor(key: string | null | undefined): string {
  return (key != null && BY_KEY.get(key)?.color) || UNKNOWN_PAPER_TYPE_COLOR;
}

/** Display label for a paper-type key, preferring the name stored on the node's `TypeRef`. */
export function paperTypeLabel(key: string | null | undefined, name?: string | null): string {
  if (name != null && name !== "") return name;
  return (key != null && BY_KEY.get(key)?.label) || key || "Unclassified";
}
