/**
 * Recent searches (slide 07: the empty search page shows the syntax and recent queries), kept per
 * browser in `localStorage`: the last {@link RECENT_QUERIES_MAX} queries that found something,
 * most recent first, without duplicates (case-insensitive).
 */

export const RECENT_QUERIES_KEY = "paperz.search.recent.v1";
export const RECENT_QUERIES_MAX = 6;

type QueryStorage = Pick<Storage, "getItem" | "setItem">;

function browserStorage(): QueryStorage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null; // storage disabled (privacy mode, sandboxed iframe)
  }
}

export function readRecentQueries(storage: QueryStorage | null = browserStorage()): string[] {
  try {
    const parsed: unknown = JSON.parse(storage?.getItem(RECENT_QUERIES_KEY) ?? "[]");
    return Array.isArray(parsed)
      ? parsed.filter((item): item is string => typeof item === "string" && item.trim() !== "").slice(0, RECENT_QUERIES_MAX)
      : [];
  } catch {
    return [];
  }
}

/** Puts `query` first and returns the new list (unchanged for an empty query). */
export function rememberQuery(query: string, storage: QueryStorage | null = browserStorage()): string[] {
  const trimmed = query.trim();
  const current = readRecentQueries(storage);
  if (trimmed === "") return current;
  const next = [trimmed, ...current.filter((item) => item.toLowerCase() !== trimmed.toLowerCase())].slice(
    0,
    RECENT_QUERIES_MAX,
  );
  try {
    storage?.setItem(RECENT_QUERIES_KEY, JSON.stringify(next));
  } catch {
    // not persisted (quota, storage disabled)
  }
  return next;
}
