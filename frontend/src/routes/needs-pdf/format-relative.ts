/**
 * Relative-time display for the needs-PDF page's "last searched" column (`pdf_searched_at`):
 * "never" for null/undefined (searched before the column existed), otherwise a compact "3 days ago"-style
 * string. `now` is injectable so tests run on a frozen clock.
 */

/** ISO datetime (or null) → relative string; "never" for null, the raw value when unparseable. */
export function formatRelativeTime(iso: string | null | undefined, now: Date = new Date()): string {
  if (iso == null) return "never";
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return iso;
  const seconds = Math.max(0, Math.floor((now.getTime() - then.getTime()) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days} day${days === 1 ? "" : "s"} ago`;
  const months = Math.floor(days / 30);
  if (months < 12) return `${months} mo ago`;
  const years = Math.floor(days / 365);
  return `${years} yr${years === 1 ? "" : "s"} ago`;
}
