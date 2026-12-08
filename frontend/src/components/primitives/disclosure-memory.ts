/**
 * Remembered open state of disclosure rows, per scope (a paper: `paper:<id>`) and row id
 * (`references`).
 *
 * Stored in `localStorage` (one JSON entry, `DISCLOSURE_STORAGE_KEY`) so a paper reopens the way
 * you left it, across reloads and sessions. Bounded: only the `MAX_REMEMBERED_SCOPES` most
 * recently changed scopes are kept, so the entry never grows with the library. Storage errors
 * (privacy mode, quota) degrade to an in-memory memory for the page's lifetime.
 */

export const DISCLOSURE_STORAGE_KEY = "paperz.disclosure.v1";
export const MAX_REMEMBERED_SCOPES = 100;

/** Least recently changed first. */
type Entries = Array<[scope: string, rows: Record<string, boolean>]>;

let cache: Entries | null = null;

function isEntries(value: unknown): value is Entries {
  return (
    Array.isArray(value) &&
    value.every(
      (entry) =>
        Array.isArray(entry) &&
        entry.length === 2 &&
        typeof entry[0] === "string" &&
        typeof entry[1] === "object" &&
        entry[1] !== null &&
        !Array.isArray(entry[1]),
    )
  );
}

function load(): Entries {
  if (cache !== null) return cache;
  cache = [];
  try {
    const raw = window.localStorage.getItem(DISCLOSURE_STORAGE_KEY);
    const parsed: unknown = raw === null ? null : JSON.parse(raw);
    if (isEntries(parsed)) cache = parsed;
  } catch {
    // Unreadable or malformed: start empty.
  }
  return cache;
}

/** The remembered state of a row, or `undefined` when it was never toggled in this scope. */
export function readRememberedOpen(scope: string, id: string): boolean | undefined {
  const entry = load().find(([key]) => key === scope);
  const value = entry?.[1][id];
  return typeof value === "boolean" ? value : undefined;
}

/** Remembers a row's state and marks its scope as the most recent. */
export function rememberOpen(scope: string, id: string, open: boolean): void {
  const entries = load();
  const index = entries.findIndex(([key]) => key === scope);
  const rows = index === -1 ? {} : (entries[index]?.[1] ?? {});
  if (index !== -1) entries.splice(index, 1);
  entries.push([scope, { ...rows, [id]: open }]);
  if (entries.length > MAX_REMEMBERED_SCOPES) entries.splice(0, entries.length - MAX_REMEMBERED_SCOPES);
  try {
    window.localStorage.setItem(DISCLOSURE_STORAGE_KEY, JSON.stringify(entries));
  } catch {
    // Kept in memory only.
  }
}

/** Test helper: forget the in-memory copy so the next read goes back to storage. */
export function resetDisclosureMemoryCache(): void {
  cache = null;
}
