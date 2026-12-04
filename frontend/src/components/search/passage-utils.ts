/**
 * Pure helpers of the search result card, kept out of `result-card.tsx` so that file only
 * exports components (react-refresh; same split as `citation-type-meta.ts`).
 */

import type { SearchPassage } from "@/components/search/use-search";

/** CSS color per annotation highlight color (the palette of `AnnotationColor`). */
export const ANNOTATION_COLOR_HEX: Record<string, string> = {
  yellow: "#eab308",
  green: "#22c55e",
  blue: "#3b82f6",
  pink: "#ec4899",
  purple: "#a855f7",
};

/** Display label of a `matched_by` entry: `fulltext` → "text", `semantic` → "meaning". */
export const MATCHED_BY_LABELS: Record<string, string> = {
  fulltext: "text",
  semantic: "meaning",
};

/** "p. 4" for a single page, "pp. 4–5" for a range (annotations report `page_from == page_to`). */
export function pageRangeLabel(
  pageFrom: number | null | undefined,
  pageTo: number | null | undefined,
): string | null {
  if (pageFrom == null) return null;
  if (pageTo == null || pageTo === pageFrom) return `p. ${pageFrom}`;
  return `pp. ${pageFrom}–${pageTo}`;
}

/** The passage text without marks (the reader's `q` param), capped at 200 chars. */
export function passageText(passage: SearchPassage): string {
  return passage.snippet.map((segment) => segment.text).join("").slice(0, 200);
}

/** Authors capped at 3, then "et al." */
export function authorsLabel(authors: readonly { name: string }[]): string {
  const names = authors.slice(0, 3).map((author) => author.name);
  if (authors.length > 3) names.push("et al.");
  return names.join(", ");
}
