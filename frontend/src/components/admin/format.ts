/** Display helpers for the admin pages: costs and counts. */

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
