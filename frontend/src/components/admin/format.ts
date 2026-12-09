/** Display helpers for the admin pages: costs, counts and times. */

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

/** ISO datetime -> localized date-time; `—` for null, raw value when unparseable. */
export function formatDateTime(iso: string | null | undefined): string {
  if (iso == null) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}
