/** Display helpers for the admin pages (kept local to `components/admin`; `lib/format.ts` is shared). */

/** USD amount -> compact display, e.g. `$0.84`; `—` for null/undefined. */
export function formatUsd(value: number | null | undefined): string {
  if (value == null) return "—";
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(value);
}

/** Token count -> grouped digits, e.g. `1,234,567`. */
export function formatNumber(value: number | null | undefined): string {
  if (value == null) return "—";
  return new Intl.NumberFormat("en-US").format(value);
}

/** ISO date (`YYYY-MM-DD`) -> localized date; passes the raw value through when unparseable. */
export function formatDate(iso: string | null | undefined): string {
  if (iso == null || iso === "") return "—";
  const date = new Date(`${iso}T00:00:00Z`);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleDateString();
}

/** ISO datetime -> localized date-time; `—` for null, raw value when unparseable. */
export function formatDateTime(iso: string | null | undefined): string {
  if (iso == null) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}
