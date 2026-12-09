/** Display helpers shared across pages. */

/** ISO datetime (or null) → localized string; `—` for null, raw value when unparseable. */
export function formatDateTime(iso: string | null): string {
  if (iso === null) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}
