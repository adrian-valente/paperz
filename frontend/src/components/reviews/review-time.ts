/**
 * Quiet times for the labels and review pages: "3 days ago" in meta lines and rows, "5 Dec,
 * 14:20" where the moment matters (revisions, saves). `now` is injectable for tests.
 */

/** "just now", "12 min ago", "3 h ago", "yesterday", "3 days ago", "5 Dec", "5 Dec 2025". */
export function formatAgo(iso: string | null | undefined, now: Date = new Date()): string {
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
  if (days === 1) return "yesterday";
  if (days < 14) return `${days} days ago`;
  return formatDay(iso, now);
}

/** "5 Dec" this year, "5 Dec 2025" otherwise. */
export function formatDay(iso: string, now: Date = new Date()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    ...(date.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }),
  });
}

/** "5 Dec, 14:20" (with the year when it is not this year). */
export function formatWhen(iso: string | null | undefined, now: Date = new Date()): string {
  if (iso == null) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const time = date.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  return `${formatDay(iso, now)}, ${time}`;
}
