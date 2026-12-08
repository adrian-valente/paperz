/**
 * Pure helpers of the search results, kept out of `result-card.tsx` so that file only exports
 * components (react-refresh; same split as `citation-type-meta.ts`).
 */

import type { SearchPassage, SnippetSegment } from "@/components/search/use-search";

/** CSS colour per annotation highlight colour: the theme's highlight swatches (light and dark);
 * purple has no swatch and borrows the theory purple. */
export const ANNOTATION_COLOR_CSS: Record<string, string> = {
  yellow: "var(--color-hl-yellow)",
  green: "var(--color-hl-green)",
  blue: "var(--color-hl-blue)",
  pink: "var(--color-hl-pink)",
  purple: "var(--color-type-theory)",
};

/** Display label of a `matched_by` entry: `fulltext` → "text", `semantic` → "meaning". */
export const MATCHED_BY_LABELS: Record<string, string> = {
  fulltext: "text",
  semantic: "meaning",
};

/** "text + meaning" for a result matched both ways (the page capitalises it). */
export function matchedByLabel(matchedBy: readonly string[]): string {
  return matchedBy.map((match) => MATCHED_BY_LABELS[match] ?? match).join(" + ");
}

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

/** Authors capped at 3, then "et al." ("A, B, C et al."). */
export function authorsLabel(authors: readonly { name: string }[]): string {
  const names = authors.slice(0, 3).map((author) => author.name).join(", ");
  return authors.length > 3 ? `${names} et al.` : names;
}

/**
 * The words of a query that should be marked in result titles: quoted phrases are split into
 * words, excluded terms (`-term`) and the `or` operator are dropped, a trailing `*` is removed;
 * words shorter than 2 characters are ignored. Lower-cased, unique.
 */
export function queryTerms(query: string): string[] {
  const terms = new Set<string>();
  for (const raw of query.replace(/["“”]/g, " ").split(/\s+/)) {
    if (raw === "" || raw.startsWith("-") || raw.toLowerCase() === "or") continue;
    const word = raw.replace(/\*+$/, "").replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "").toLowerCase();
    if (word.length >= 2) terms.add(word);
  }
  return [...terms];
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Splits `text` into snippet segments with every word that starts with one of `terms` marked
 * ("harness" marks "Harnesses"), the way the API marks passages. No terms: one plain segment.
 */
export function highlightTerms(text: string, terms: readonly string[]): SnippetSegment[] {
  if (terms.length === 0 || text === "") return [{ text, match: false }];
  const pattern = new RegExp(
    `(?<![\\p{L}\\p{N}])(?:${terms.map(escapeRegExp).join("|")})[\\p{L}\\p{N}'’-]*`,
    "giu",
  );
  const segments: SnippetSegment[] = [];
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    const start = match.index;
    if (start > last) segments.push({ text: text.slice(last, start), match: false });
    segments.push({ text: match[0], match: true });
    last = start + match[0].length;
  }
  if (last < text.length) segments.push({ text: text.slice(last), match: false });
  return segments;
}
