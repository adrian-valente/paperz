/**
 * Compact author line for the graph side panel (user feedback: show the first 3 authors, then
 * "et al." when there are more). Pure so vitest covers the 0/1/3/5-author cases directly; the
 * panel renders the string above the tldr, fed from `GET /papers/{id}` (`authors`), which the
 * panel already loads for the tldr.
 */

/** How many author names are spelled out before "et al.". */
export const AUTHORS_SHORT_MAX = 3;

/**
 * Format authors as "A, B, C" (up to `max` names) or "A, B, C et al. (N)" when there are more
 * than `max`. Returns `null` for an empty list (the caller renders a placeholder instead).
 */
export function formatAuthorsShort(
  authors: readonly { name: string }[],
  max: number = AUTHORS_SHORT_MAX,
): string | null {
  if (authors.length === 0) return null;
  const names = authors.slice(0, max).map((author) => author.name);
  if (authors.length <= max) return names.join(", ");
  return `${names.join(", ")} et al. (${authors.length})`;
}
