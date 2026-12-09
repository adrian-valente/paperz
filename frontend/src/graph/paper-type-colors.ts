/**
 * Node colors of the local graph view: one color per default paper type (design §6.5 table,
 * keys as seeded into `paper_types`). A node without a classification (not analyzed yet) falls
 * back to a neutral gray.
 *
 * If the taxonomy is extended in the admin UI, unknown keys fall back to
 * {@link UNKNOWN_PAPER_TYPE_COLOR} until a color is assigned here.
 */

import { paperTypeColor as sharedPaperTypeColor } from "@/components/papers/paper-type-colors";

interface PaperTypeStyle {
  /** Taxonomy key (`paper_types.key`). */
  key: string;
  /** Node fill/border color. */
  color: string;
}

/** The default paper types (design §6.5, plus `experiment`) with their graph colors. */
export const DEFAULT_PAPER_TYPES: readonly PaperTypeStyle[] = [
  { key: "observation", color: sharedPaperTypeColor("observation") },
  { key: "experiment", color: sharedPaperTypeColor("experiment") },
  { key: "method", color: sharedPaperTypeColor("method") },
  { key: "theory", color: sharedPaperTypeColor("theory") },
  { key: "proof", color: sharedPaperTypeColor("proof") },
  { key: "review", color: sharedPaperTypeColor("review") },
  { key: "opinion", color: sharedPaperTypeColor("opinion") },
];

/** Color for nodes whose `primary_type` is null or not in {@link DEFAULT_PAPER_TYPES}. */
export const UNKNOWN_PAPER_TYPE_COLOR = "#9ca3af";

const BY_KEY = new Map(DEFAULT_PAPER_TYPES.map((type) => [type.key, type]));

/** Node color for a paper-type key (gray when unknown or unset). */
export function paperTypeColor(key: string | null | undefined): string {
  return (key != null && BY_KEY.get(key)?.color) || UNKNOWN_PAPER_TYPE_COLOR;
}
