/**
 * Compact author line for the graph side panel: the first 3 authors, then "et al." when there are
 * more. The panel renders it above the tldr, from the `authors` of the `GET /papers/{id}` it
 * already loads for the tldr.
 */

/** How many author names are spelled out before "et al.". */
const AUTHORS_SHORT_MAX = 3;

/**
 * Format authors as "A, B, C" (up to 3 names) or "A, B, C et al. (N)" when there are more.
 * Returns `null` for an empty list (the caller renders a placeholder instead).
 */
export function formatAuthorsShort(authors: readonly { name: string }[]): string | null {
  if (authors.length === 0) return null;
  const names = authors.slice(0, AUTHORS_SHORT_MAX).map((author) => author.name);
  if (authors.length <= AUTHORS_SHORT_MAX) return names.join(", ");
  return `${names.join(", ")} et al. (${authors.length})`;
}
